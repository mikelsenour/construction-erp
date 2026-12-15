from datetime import date
from decimal import Decimal, InvalidOperation

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from procurement.models import PurchaseOrder
from projects.access import projects_for_user

from . import reports
from .models import (
    Account, AccountingError, AccountingPeriod, CashbookEntry, JournalEntry,
    JournalLine, SupplierInvoice, SupplierPayment,
)
from .posting import pending_counts, post_pending


@admin.register(Account)
class AccountAdmin(AuditedAdmin):
    list_display = (
        "code", "name", "account_type", "role", "is_bank", "allow_manual",
        "is_active", "current_balance",
    )
    list_filter = ("account_type", "is_bank", "is_active")
    search_fields = ("code", "name")

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.lines.exists():
            return AuditedAdmin.readonly_fields + ("code", "account_type", "role")
        return AuditedAdmin.readonly_fields

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Balance")
    def current_balance(self, obj):
        return f"{obj.balance():,.2f}"


@admin.register(AccountingPeriod)
class AccountingPeriodAdmin(admin.ModelAdmin):
    list_display = ("start_date", "end_date", "status", "closed_by", "closed_at")
    list_filter = ("status",)
    actions = ["close_action", "reopen_action"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_close_permission(self, request):
        return request.user.has_perm("accounting.close_accountingperiod")

    def has_reopen_permission(self, request):
        return request.user.has_perm("accounting.reopen_accountingperiod")

    def _run(self, request, queryset, method, text):
        for period in queryset.order_by("start_date" if method == "close" else "-start_date"):
            try:
                getattr(period, method)(request.user)
            except AccountingError as exc:
                self.message_user(request, f"{period}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"{period.start_date:%B %Y} {text}.", messages.SUCCESS)

    @admin.action(description="Close the selected periods", permissions=["close"])
    def close_action(self, request, queryset):
        self._run(request, queryset, "close", "closed")

    @admin.action(description="Reopen the selected periods", permissions=["reopen"])
    def reopen_action(self, request, queryset):
        self._run(request, queryset, "reopen", "reopened")


class JournalLineInline(admin.TabularInline):
    model = JournalLine
    extra = 4
    fields = ("account", "project", "description", "debit", "credit")

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "account":
            kwargs["queryset"] = Account.objects.filter(is_active=True, allow_manual=True)
        elif db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


def _date(request, name, default):
    value = request.GET.get(name, "")
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


def _filter(name, label, kind, value, choices=None):
    return {"name": name, "label": label, "type": kind, "value": value, "choices": choices}


@admin.register(JournalEntry)
class JournalEntryAdmin(ApprovalAdminMixin, AuditedAdmin):
    change_list_template = "admin/accounting/journal_change_list.html"
    list_display = (
        "entry_number", "entry_date", "description", "source_type",
        "debit_display", "credit_display", "status",
    )
    list_filter = ("status", "source_type", "period")
    date_hierarchy = "entry_date"
    search_fields = ("entry_number", "description", "source_key")
    inlines = [JournalLineInline]
    actions = ApprovalAdminMixin.approval_actions + ["reverse_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "entry_number", "status", "source_type", "source_key", "reverses",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "balance_summary",
        )
        if obj and not obj.is_editable:
            return base + ("entry_date", "description")
        return base

    @admin.display(description="Debits")
    def debit_display(self, obj):
        return f"{obj.total_debit:,.2f}"

    @admin.display(description="Credits")
    def credit_display(self, obj):
        return f"{obj.total_credit:,.2f}"

    @admin.display(description="Balance check")
    def balance_summary(self, obj):
        if not obj.pk:
            return "-"
        diff = obj.total_debit - obj.total_credit
        return (
            f"Debits {obj.total_debit:,.2f}, credits {obj.total_credit:,.2f}: "
            + ("balanced" if diff == 0 else f"OUT OF BALANCE by {abs(diff):,.2f}")
        )

    def has_reverse_permission(self, request):
        return request.user.has_perm("accounting.reverse_journalentry")

    @admin.action(description="Reverse the selected posted entries", permissions=["reverse"])
    def reverse_action(self, request, queryset):
        for entry in queryset:
            try:
                reversal = entry.reverse(request.user)
            except AccountingError as exc:
                self.message_user(request, f"{entry}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"Created {reversal}.", messages.SUCCESS)

    # ---- pages
    def get_urls(self):
        wrap = self.admin_site.admin_view
        custom = [
            path("post-pending/", wrap(self.post_pending_view), name="accounting_post_pending"),
            path("trial-balance/", wrap(self.trial_balance_view), name="accounting_trial_balance"),
            path("profit-and-loss/", wrap(self.pnl_view), name="accounting_pnl"),
            path("balance-sheet/", wrap(self.balance_sheet_view), name="accounting_balance_sheet"),
            path("cash-flow/", wrap(self.cash_flow_view), name="accounting_cash_flow"),
            path("ledger/", wrap(self.ledger_view), name="accounting_ledger"),
            path("payables-ageing/", wrap(self.ap_view), name="accounting_ap_ageing"),
            path("control-check/", wrap(self.control_view), name="accounting_controls"),
            path("reconciliation/", wrap(self.reconciliation_view), name="accounting_reconciliation"),
        ]
        return custom + super().get_urls()

    def _page(self, request, context, filters):
        context.update(self.admin_site.each_context(request))
        context.update(opts=JournalEntry._meta, filters=filters)
        return TemplateResponse(request, "admin/accounting/report.html", context)

    def _check(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied

    def post_pending_view(self, request):
        if not request.user.has_perm("accounting.post_to_ledger"):
            raise PermissionDenied
        results = None
        if request.method == "POST":
            posted, errors = post_pending(request.user)
            results = {"posted": posted, "errors": errors}
        context = {
            "counts": pending_counts(), "results": results,
            "title": "Post pending transactions", "opts": JournalEntry._meta,
        }
        context.update(self.admin_site.each_context(request))
        return TemplateResponse(request, "admin/accounting/post_pending.html", context)

    def trial_balance_view(self, request):
        self._check(request)
        today = timezone.localdate()
        as_at = _date(request, "as_at", today)
        return self._page(request, reports.trial_balance(as_at),
                          [_filter("as_at", "As at", "date", as_at.isoformat())])

    def pnl_view(self, request):
        self._check(request)
        today = timezone.localdate()
        start = _date(request, "from", reports.fy_start(today))
        end = _date(request, "to", today)
        project_id = request.GET.get("project", "")
        projects = projects_for_user(request.user)
        project = projects.filter(pk=project_id).first() if project_id.isdigit() else None
        choices = [("", "Whole company")] + [(p.pk, str(p)) for p in projects]
        return self._page(request, reports.profit_and_loss(start, end, project), [
            _filter("from", "From", "date", start.isoformat()),
            _filter("to", "To", "date", end.isoformat()),
            _filter("project", "Project", "select", project.pk if project else "", choices),
        ])

    def balance_sheet_view(self, request):
        self._check(request)
        as_at = _date(request, "as_at", timezone.localdate())
        return self._page(request, reports.balance_sheet(as_at),
                          [_filter("as_at", "As at", "date", as_at.isoformat())])

    def cash_flow_view(self, request):
        self._check(request)
        today = timezone.localdate()
        start = _date(request, "from", reports.fy_start(today))
        end = _date(request, "to", today)
        return self._page(request, reports.cash_flow(start, end), [
            _filter("from", "From", "date", start.isoformat()),
            _filter("to", "To", "date", end.isoformat()),
        ])

    def ledger_view(self, request):
        self._check(request)
        today = timezone.localdate()
        start = _date(request, "from", reports.fy_start(today))
        end = _date(request, "to", today)
        accounts = Account.objects.all()
        account_id = request.GET.get("account", "")
        account = accounts.filter(pk=account_id).first() if account_id.isdigit() else accounts.first()
        if account is None:
            raise Http404
        choices = [(a.pk, str(a)) for a in accounts]
        return self._page(request, reports.general_ledger(account, start, end), [
            _filter("account", "Account", "select", account.pk, choices),
            _filter("from", "From", "date", start.isoformat()),
            _filter("to", "To", "date", end.isoformat()),
        ])

    def ap_view(self, request):
        self._check(request)
        return self._page(request, reports.ap_ageing(), [])

    def control_view(self, request):
        self._check(request)
        return self._page(request, reports.control_check(), [])

    def reconciliation_view(self, request):
        self._check(request)
        banks = Account.objects.filter(Q(is_bank=True) | Q(role="cash"))
        account_id = request.GET.get("account", "")
        account = banks.filter(pk=account_id).first() if account_id.isdigit() else banks.first()
        if account is None:
            raise Http404
        as_at = _date(request, "as_at", timezone.localdate())
        raw = request.GET.get("statement_balance", "").replace(",", "").strip()
        try:
            statement = Decimal(raw) if raw else None
        except InvalidOperation:
            statement = None
        return self._page(request, reports.bank_reconciliation(account, as_at, statement), [
            _filter("account", "Account", "select", account.pk, [(a.pk, str(a)) for a in banks]),
            _filter("as_at", "As at", "date", as_at.isoformat()),
            _filter("statement_balance", "Statement balance", "text", raw),
        ])


@admin.register(JournalLine)
class JournalLineAdmin(admin.ModelAdmin):
    list_display = ("entry", "account", "project", "description", "debit", "credit", "reconciled_on")
    list_filter = ("account", "reconciled_on")
    search_fields = ("description", "entry__entry_number", "entry__description")
    actions = ["reconcile_action", "unreconcile_action"]

    def get_queryset(self, request):
        return super().get_queryset(request).filter(entry__status="approved").select_related(
            "entry", "account", "project"
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_reconcile_permission(self, request):
        return request.user.has_perm("accounting.reconcile_journalline")

    @admin.action(description="Mark as reconciled (they appear on the bank statement)",
                  permissions=["reconcile"])
    def reconcile_action(self, request, queryset):
        count = queryset.filter(account__is_bank=True, reconciled_on__isnull=True).update(
            reconciled_on=timezone.localdate(), reconciled_by=request.user
        )
        self.message_user(request, f"{count} line(s) marked as reconciled.", messages.SUCCESS)

    @admin.action(description="Remove the reconciled mark", permissions=["reconcile"])
    def unreconcile_action(self, request, queryset):
        count = queryset.exclude(reconciled_on__isnull=True).update(
            reconciled_on=None, reconciled_by=None
        )
        self.message_user(request, f"{count} line(s) un-reconciled.", messages.SUCCESS)


@admin.register(SupplierInvoice)
class SupplierInvoiceAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "invoice_number", "supplier", "supplier_invoice_number", "invoice_date",
        "due_date", "net_amount", "vat_amount", "status", "payment_status",
    )
    list_filter = ("status", "invoice_type")
    date_hierarchy = "invoice_date"
    search_fields = ("invoice_number", "supplier_invoice_number", "supplier__name", "description")
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "invoice_number", "status", "cost_entry", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history",
            "match_summary", "payment_summary",
        )
        if obj and not obj.is_editable:
            return base + (
                "supplier", "invoice_type", "purchase_order", "project", "expense_account",
                "cost_category", "supplier_invoice_number", "invoice_date", "due_date",
                "description", "net_amount", "vat_amount", "override_reason",
            )
        return base

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "supplier":
            kwargs["queryset"] = db_field.related_model.objects.filter(status="active")
        elif db_field.name == "purchase_order":
            kwargs["queryset"] = PurchaseOrder.objects.filter(
                status__in=["issued", "acknowledged", "partially_delivered", "completed"]
            )
        elif db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        elif db_field.name == "expense_account":
            kwargs["queryset"] = Account.objects.filter(account_type="expense", is_active=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Three-way match")
    def match_summary(self, obj):
        if not obj.pk or obj.invoice_type != "po" or not obj.purchase_order_id:
            return "-"
        rows = [
            ("Goods received on the order (excl. VAT)", obj.po_received_value()),
            ("Already invoiced", obj.po_invoiced_before()),
            ("Received and not yet invoiced", obj.uninvoiced_received()),
            ("This invoice (excl. VAT)", obj.net_amount),
        ]
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td><td style='text-align:right'>{}</td></tr>",
                ((label, f"{value:,.2f}") for label, value in rows),
            ),
        )

    @admin.display(description="Payments")
    def payment_summary(self, obj):
        if not obj.pk or obj.status != "approved":
            return "-"
        return f"Paid {obj.paid_total:,.2f} of {obj.total:,.2f}; balance {obj.balance:,.2f} ({obj.payment_status})"


@admin.register(SupplierPayment)
class SupplierPaymentAdmin(AuditedAdmin):
    list_display = ("payment_date", "invoice", "amount", "method", "reference")
    list_filter = ("method",)
    date_hierarchy = "payment_date"
    search_fields = ("reference", "invoice__invoice_number", "invoice__supplier__name")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "invoice":
            open_ids = [i.pk for i in SupplierInvoice.objects.filter(status="approved") if i.balance > 0]
            kwargs["queryset"] = SupplierInvoice.objects.filter(pk__in=open_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(CashbookEntry)
class CashbookEntryAdmin(AuditedAdmin):
    list_display = ("entry_number", "entry_date", "kind", "bank_account", "counter_account", "amount", "party", "description")
    list_filter = ("kind", "bank_account")
    date_hierarchy = "entry_date"
    search_fields = ("entry_number", "description", "party", "reference")
    readonly_fields = AuditedAdmin.readonly_fields + ("entry_number",)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "bank_account":
            kwargs["queryset"] = Account.objects.filter(Q(is_bank=True) | Q(role="cash"), is_active=True)
        elif db_field.name == "counter_account":
            kwargs["queryset"] = Account.objects.filter(is_active=True, allow_manual=True)
        elif db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(status="cancelled")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False