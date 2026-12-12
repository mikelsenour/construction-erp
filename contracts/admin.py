from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join
from decimal import Decimal

from core.admin import ApprovalAdminMixin, AuditedAdmin
from core.models import ApprovalError
from projects.access import projects_for_user

from .models import (
    ApplicationBOQLine, ApplicationVariationLine, ClientApplication,
    ClientContract, ClientVariation, ContractNotice, ContractObligation,
    VariationDocument,ClientCreditNote, ClientInvoice, ClientReceipt,
)
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404
from django.template.response import TemplateResponse
from django.urls import path

from clients.models import Client
from .receivables import ageing, statement


class ObligationInline(admin.TabularInline):
    model = ContractObligation
    extra = 1
    fields = ("description", "responsible", "due_date", "completed", "notes")


class NoticeInline(admin.TabularInline):
    model = ContractNotice
    extra = 1
    fields = (
        "notice_date", "direction", "notice_type", "subject", "document",
        "response_due", "responded", "notes",
    )


@admin.register(ClientContract)
class ClientContractAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "contract_number", "project", "contract_reference",
        "contract_sum", "revised_display", "status",
    )
    list_filter = ("status",)
    search_fields = (
        "contract_number", "contract_reference", "title",
        "project__project_number", "project__name",
    )
    inlines = [ObligationInline, NoticeInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "contract_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment",
            "approval_history", "totals_summary",
        )
        if obj is None:
            return base
        fixed = base + ("project",)
        if not obj.is_editable:
            return fixed + (
                "contract_reference", "title", "scope", "contract_sum",
                "vat_percent", "retention_percent", "retention_limit_percent",
                "payment_terms_days", "defects_liability_months",
                "start_date", "completion_date", "signed_contract",
            )
        return fixed

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(
                status__in=["awarded", "active"], client_contract__isnull=True
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Revised sum")
    def revised_display(self, obj):
        return f"{obj.revised_sum:,.2f}"

    @admin.display(description="Contract position")
    def totals_summary(self, obj):
        if not obj.pk:
            return "-"
        rows = [
            ("Original contract sum", f"{obj.contract_sum:,.2f}"),
            ("Approved variations", f"{obj.variations_total:,.2f}"),
            ("Revised contract sum", f"{obj.revised_sum:,.2f}"),
            ("Original completion date", f"{obj.completion_date:%d %b %Y}"),
            ("Approved time extensions (days)", str(obj.time_extension_days)),
            ("Revised completion date", f"{obj.revised_completion_date:%d %b %Y}"),
            ("Certified to date (gross)", f"{obj.certified_gross:,.2f}"),
            ("Retention held", f"{obj.retention_held:,.2f}"),
        ]
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right'>{}</td></tr>",
                rows,
            ),
        )


class VariationDocumentInline(admin.TabularInline):
    model = VariationDocument
    extra = 2

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(ClientVariation)
class ClientVariationAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "variation_number", "contract", "title", "amount",
        "time_extension_days", "status",
    )
    list_filter = ("status", "source")
    search_fields = ("variation_number", "title", "contract__contract_number")
    inlines = [VariationDocumentInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "variation_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + (
                "contract", "title", "description", "reason", "source", "amount",
                "estimated_cost", "time_extension_days",
                "client_approval_reference", "client_approval_date",
            )
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(contract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "contract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = ClientContract.objects.filter(
                status="approved", project__in=allowed
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

class BOQLineInline(admin.TabularInline):
    model = ApplicationBOQLine
    extra = 0
    fields = (
        "item_display", "contract_qty", "rate_display", "previous_display",
        "claimed_quantity", "site_progress_display", "certified_quantity",
        "claimed_value_display",
    )

    @admin.display(description="Item")
    def item_display(self, obj):
        return f"{obj.boq_item.item_number} {obj.boq_item.description[:60]}" if obj.pk else "-"

    @admin.display(description="BOQ quantity")
    def contract_qty(self, obj):
        return f"{obj.boq_item.quantity:,.3f} {obj.boq_item.unit}" if obj.pk else "-"

    @admin.display(description="Rate")
    def rate_display(self, obj):
        return f"{obj.boq_item.rate:,.2f}" if obj.pk else "-"

    @admin.display(description="Certified before")
    def previous_display(self, obj):
        return f"{obj.previous_quantity:,.3f}" if obj.pk else "-"

    @admin.display(description="Site progress (diaries)")
    def site_progress_display(self, obj):
        if not obj.pk:
            return "-"
        progress = obj.site_progress
        return "-" if progress is None else f"{progress:,.3f}"

    @admin.display(description="Claimed value")
    def claimed_value_display(self, obj):
        return f"{obj.claimed_value:,.2f}" if obj.pk else "-"

    def get_readonly_fields(self, request, obj=None):
        always = (
            "item_display", "contract_qty", "rate_display", "previous_display",
            "site_progress_display", "claimed_value_display",
        )
        if obj is not None and obj.is_editable:
            return always + ("certified_quantity",)
        if obj is not None and obj.status == "sent":
            return always + ("claimed_quantity",)
        return always + ("claimed_quantity", "certified_quantity")

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


class VariationLineInline(admin.TabularInline):
    model = ApplicationVariationLine
    extra = 0
    fields = ("variation_display", "claimed_percent", "certified_percent")

    @admin.display(description="Variation")
    def variation_display(self, obj):
        return f"{obj.variation.variation_number} ({obj.variation.amount:,.2f})" if obj.pk else "-"

    def get_readonly_fields(self, request, obj=None):
        always = ("variation_display",)
        if obj is not None and obj.is_editable:
            return always + ("certified_percent",)
        if obj is not None and obj.status == "sent":
            return always + ("claimed_percent",)
        return always + ("claimed_percent", "certified_percent")

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ClientApplication)
class ClientApplicationAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "application_number", "contract", "sequence", "period_end",
        "status", "claimed_due", "certified_due",
    )
    list_filter = ("status",)
    search_fields = (
        "application_number", "certificate_number",
        "contract__contract_number", "contract__project__project_number",
    )
    inlines = [BOQLineInline, VariationLineInline]
    actions = ApprovalAdminMixin.approval_actions + [
        "mark_sent_action", "certify_action", "client_reject_action","raise_invoice_action",
    ]
    def has_raise_invoice_permission(self, request):
        return request.user.has_perm("contracts.raise_clientinvoice")

    @admin.action(description="Raise an invoice for the certified amount",
                  permissions=["raise_invoice"])
    def raise_invoice_action(self, request, queryset):
        for application in queryset:
            try:
                invoice = application.raise_invoice(request.user)
            except ApprovalError as exc:
                self.message_user(request, f"{application}: {exc}", messages.ERROR)
            else:
                self.message_user(
                    request, f"Raised {invoice} for {application}.", messages.SUCCESS
                )

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "application_number", "sequence", "boq", "status", "sent_date",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "summary",
        )
        header = (
            "period_end", "other_deductions", "deductions_note",
            "retention_release", "remarks",
        )
        client = ("certificate_number", "certificate_date", "client_comments")
        if obj is None:
            return base + client
        fixed = base + ("contract",)
        if obj.is_editable:
            return fixed + client
        if obj.status == "sent":
            return fixed + header
        return fixed + header + client

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(contract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "contract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = ClientContract.objects.filter(
                status="approved", project__in=allowed
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Claimed: amount due")
    def claimed_due(self, obj):
        return f"{obj.figures('claimed')['amount_due']:,.2f}"

    @admin.display(description="Certified: amount due")
    def certified_due(self, obj):
        figures = obj.figures("certified")
        return f"{figures['amount_due']:,.2f}" if figures else "-"

    @admin.display(description="Valuation summary")
    def summary(self, obj):
        if not obj.pk:
            return "Save the application first. The BOQ rows will then appear."
        claimed = obj.figures("claimed")
        certified = obj.figures("certified")
        contract = obj.contract
        labels = [
            ("gross_to_date", "Gross value to date"),
            ("work_this_period", "Work this period"),
            ("retention_this_period", f"Less retention this period ({contract.retention_percent}%)"),
            ("other_deductions", "Less other deductions"),
            ("retention_release", "Add retention released"),
            ("vat_amount", f"VAT ({contract.vat_percent}%)"),
            ("withholding_tax_amount", "Less tax withheld by client"),
            ("amount_due", "AMOUNT DUE"),
        ]
        rows = []
        for key, label in labels:
            rows.append((
                label,
                f"{claimed[key]:,.2f}",
                f"{certified[key]:,.2f}" if certified else "-",
            ))
        return format_html(
            "<table><tr><th></th><th style='padding:0 1em'>Claimed</th>"
            "<th style='padding:0 1em'>Certified</th></tr>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right;padding:0 1em'>{}</td>"
                "<td style='text-align:right;padding:0 1em'>{}</td></tr>",
                rows,
            ),
        )

    def has_certify_permission(self, request):
        return request.user.has_perm("contracts.certify_clientapplication")

    def _run(self, request, queryset, method, done_text):
        done = 0
        for application in queryset:
            try:
                getattr(application, method)(request.user)
            except ApprovalError as exc:
                self.message_user(request, f"{application}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} application(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Mark as sent to the client", permissions=["certify"])
    def mark_sent_action(self, request, queryset):
        self._run(request, queryset, "mark_sent", "marked as sent")

    @admin.action(
        description="Record the client's certificate (enter certified quantities and certificate details, save first)",
        permissions=["certify"],
    )
    def certify_action(self, request, queryset):
        self._run(request, queryset, "certify", "certified")

    @admin.action(
        description="Record rejection by the client (enter the reasons in the comments, save first)",
        permissions=["certify"],
    )
    def client_reject_action(self, request, queryset):
        self._run(request, queryset, "client_reject", "recorded as rejected")

def _invoices_for(user):
    allowed = projects_for_user(user).values("pk")
    return ClientInvoice.objects.filter(contract__project__in=allowed)


@admin.register(ClientInvoice)
class ClientInvoiceAdmin(AuditedAdmin):
    list_display = (
        "invoice_number", "contract", "client_name", "invoice_date",
        "due_date", "amount", "balance_display", "payment_status",
    )
    list_filter = ("invoice_type",)
    date_hierarchy = "invoice_date"
    search_fields = (
        "invoice_number", "description", "contract__contract_number",
        "contract__project__client__name",
    )

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + ("invoice_number", "invoice_type", "breakdown")
        if obj:
            return base + ("contract", "invoice_date", "due_date", "description", "net_amount")
        return base

    def get_queryset(self, request):
        return _invoices_for(request.user)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "contract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = ClientContract.objects.filter(
                status="approved", project__in=allowed
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False

    @admin.display(description="Client")
    def client_name(self, obj):
        return obj.client.name

    @admin.display(description="Balance")
    def balance_display(self, obj):
        return f"{obj.balance:,.2f}"

    @admin.display(description="Invoice breakdown")
    def breakdown(self, obj):
        if not obj.pk:
            return "-"
        rows = []
        if obj.figures:
            f = {k: Decimal(v) for k, v in obj.figures.items()}
            rows += [
                ("Work this period", f["work_this_period"]),
                ("Less retention withheld", f["retention_this_period"]),
                ("Less other deductions", f["other_deductions"]),
                ("Add retention released", f["retention_release"]),
                ("VAT", f["vat_amount"]),
                ("Less tax withheld by client", f["withholding_tax_amount"]),
            ]
        else:
            rows += [("Taxable value", obj.net_amount), ("VAT", obj.vat_amount)]
        rows += [
            ("TOTAL DUE FROM CLIENT", obj.amount),
            ("Received", obj.receipts_total),
            ("Credit notes", obj.credits_total),
            ("BALANCE", obj.balance),
        ]
        return format_html(
            "<table>{}</table>",
            format_html_join(
                "",
                "<tr><td style='padding-right:2em'>{}</td>"
                "<td style='text-align:right'>{}</td></tr>",
                ((label, f"{value:,.2f}") for label, value in rows),
            ),
        )

    def get_urls(self):
        custom = [
            path("ageing/", self.admin_site.admin_view(self.ageing_view),
                 name="contracts_ageing"),
            path("statement/<int:client_id>/",
                 self.admin_site.admin_view(self.statement_view),
                 name="contracts_statement"),
        ]
        return custom + super().get_urls()

    def ageing_view(self, request):
        if not self.has_view_permission(request):
            raise PermissionDenied
        context = ageing(self.get_queryset(request))
        context.update(self.admin_site.each_context(request))
        context["opts"] = ClientInvoice._meta
        context["title"] = "Receivables ageing"
        return TemplateResponse(request, "admin/contracts/ageing.html", context)

    def statement_view(self, request, client_id):
        if not self.has_view_permission(request):
            raise PermissionDenied
        client = get_object_or_404(Client, pk=client_id)
        invoices = self.get_queryset(request).filter(contract__project__client=client)
        context = statement(client, invoices)
        context.update(self.admin_site.each_context(request))
        context["opts"] = ClientInvoice._meta
        context["title"] = f"Statement: {client.name}"
        return TemplateResponse(request, "admin/contracts/statement.html", context)


@admin.register(ClientReceipt)
class ClientReceiptAdmin(AuditedAdmin):
    list_display = ("receipt_number", "receipt_date", "invoice", "amount", "method", "reference")
    list_filter = ("method",)
    date_hierarchy = "receipt_date"
    search_fields = ("receipt_number", "reference", "invoice__invoice_number")
    readonly_fields = AuditedAdmin.readonly_fields + ("receipt_number",)

    def get_queryset(self, request):
        allowed = projects_for_user(request.user).values("pk")
        return super().get_queryset(request).filter(invoice__contract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "invoice":
            open_ids = [i.pk for i in _invoices_for(request.user) if i.balance > 0]
            kwargs["queryset"] = ClientInvoice.objects.filter(pk__in=open_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(ClientCreditNote)
class ClientCreditNoteAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("credit_number", "invoice", "credit_date", "amount", "status")
    list_filter = ("status",)
    search_fields = ("credit_number", "invoice__invoice_number", "reason")
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "credit_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + ("invoice", "credit_date", "amount", "reason")
        return base

    def get_queryset(self, request):
        allowed = projects_for_user(request.user).values("pk")
        return super().get_queryset(request).filter(invoice__contract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "invoice":
            open_ids = [i.pk for i in _invoices_for(request.user) if i.balance > 0]
            kwargs["queryset"] = ClientInvoice.objects.filter(pk__in=open_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)