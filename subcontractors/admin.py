from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .models import (
    ApplicationLine, Subcontract, SubcontractApplication, SubcontractError,
    SubcontractMilestone, SubcontractPayment, Subcontractor,
    SubcontractorBankAccount, SubcontractorDocument, SubcontractorEvaluation,
    SubcontractVariation,
)


class BankAccountInline(admin.TabularInline):
    model = SubcontractorBankAccount
    extra = 0
    fields = ("bank_name", "branch", "account_name", "account_number", "mobile_money_number")


class DocumentInline(admin.TabularInline):
    model = SubcontractorDocument
    extra = 1
    fields = ("doc_type", "title", "file", "expiry_date")


@admin.register(Subcontractor)
class SubcontractorAdmin(AuditedAdmin):
    list_display = (
        "subcontractor_number", "name", "trade", "phone", "status",
        "compliance_display", "rating_display",
    )
    list_filter = ("status", "vat_registered")
    search_fields = ("subcontractor_number", "name", "trade", "kra_pin", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("subcontractor_number",)
    inlines = [DocumentInline, BankAccountInline]

    @admin.display(description="Compliance")
    def compliance_display(self, obj):
        issues = obj.compliance_issues()
        return "; ".join(issues) if issues else "OK"

    @admin.display(description="Average rating")
    def rating_display(self, obj):
        return obj.average_rating if obj.average_rating is not None else "-"


@admin.register(SubcontractorBankAccount)
class SubcontractorBankAccountAdmin(AuditedAdmin):
    list_display = ("subcontractor", "bank_name", "account_name", "account_number")
    search_fields = ("subcontractor__name", "account_name", "bank_name")
    autocomplete_fields = ("subcontractor",)


class MilestoneInline(admin.TabularInline):
    model = SubcontractMilestone
    extra = 3
    fields = ("description", "due_date", "amount", "sort_order", "is_variation")
    readonly_fields = ("is_variation",)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(Subcontract)
class SubcontractAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "subcontract_number", "project", "subcontractor", "title",
        "contract_amount", "revised_display", "status",
    )
    list_filter = ("status",)
    search_fields = (
        "subcontract_number", "title", "subcontractor__name",
        "project__project_number", "project__name",
    )
    inlines = [MilestoneInline]
    actions = ApprovalAdminMixin.approval_actions + [
        "complete_subcontract", "terminate_subcontract",
    ]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "subcontract_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment",
            "approval_history", "totals_summary",
        )
        if obj is None or obj.status != "approved":
            base = base + ("closure_note",)
        if obj and not obj.is_editable:
            return base + (
                "project", "subcontractor", "title", "scope", "contract_amount",
                "retention_percent", "vat_percent", "withholding_tax_percent",
                "payment_terms_days", "start_date", "completion_date",
                "signed_agreement",
            )
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(
                status__in=["awarded", "active"]
            )
        elif db_field.name == "subcontractor":
            kwargs["queryset"] = Subcontractor.objects.filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Revised amount")
    def revised_display(self, obj):
        return f"{obj.revised_amount:,.2f}"

    @admin.display(description="Amounts")
    def totals_summary(self, obj):
        if not obj.pk:
            return "-"
        rows = [
            ("Contract amount", f"{obj.contract_amount:,.2f}"),
            ("Approved variations", f"{obj.variations_total:,.2f}"),
            ("Revised contract amount", f"{obj.revised_amount:,.2f}"),
            ("Original milestones total", f"{obj.milestones_total:,.2f}"),
            ("Certified for payment (incl. VAT)", f"{obj.certified_total:,.2f}"),
            ("Paid", f"{obj.paid_total:,.2f}"),
            ("Outstanding", f"{obj.outstanding_balance:,.2f}"),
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

    def has_close_permission(self, request):
        return request.user.has_perm("subcontractors.close_subcontract")

    def _run(self, request, queryset, method, done_text):
        done = 0
        for contract in queryset:
            try:
                getattr(contract, method)(request.user)
            except SubcontractError as exc:
                self.message_user(request, f"{contract}: {exc}", messages.ERROR)
            else:
                done += 1
        if done:
            self.message_user(request, f"{done} subcontract(s) {done_text}.", messages.SUCCESS)

    @admin.action(description="Mark selected as completed (all work valued at 100%%)",
                  permissions=["close"])
    def complete_subcontract(self, request, queryset):
        self._run(request, queryset, "complete", "completed")

    @admin.action(description="Terminate selected (enter the reason in the closing note first)",
                  permissions=["close"])
    def terminate_subcontract(self, request, queryset):
        self._run(request, queryset, "terminate", "terminated")


@admin.register(SubcontractVariation)
class SubcontractVariationAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("variation_number", "subcontract", "description", "amount", "status")
    list_filter = ("status",)
    search_fields = ("variation_number", "description", "subcontract__subcontract_number")
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "variation_number", "status", "submitted_by", "submitted_at",
            "decided_by", "decided_at", "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + ("subcontract", "description", "reason", "amount")
        return base

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(subcontract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "subcontract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = Subcontract.objects.filter(
                status="approved", project__in=allowed
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


@admin.register(SubcontractorEvaluation)
class SubcontractorEvaluationAdmin(AuditedAdmin):
    list_display = (
        "subcontract", "evaluation_date", "quality_rating", "timeliness_rating",
        "safety_rating", "cooperation_rating", "average_display",
    )
    search_fields = ("subcontract__subcontract_number", "subcontract__subcontractor__name")

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(subcontract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "subcontract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = Subcontract.objects.filter(project__in=allowed)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Average")
    def average_display(self, obj):
        return f"{obj.average:.1f}"

class ApplicationLineInline(admin.TabularInline):
    model = ApplicationLine
    extra = 0
    fields = (
        "milestone", "milestone_amount", "previous_display",
        "cumulative_percent", "value_display",
    )
    readonly_fields = ("milestone", "milestone_amount", "previous_display", "value_display")

    @admin.display(description="Milestone amount")
    def milestone_amount(self, obj):
        return f"{obj.milestone.amount:,.2f}" if obj.pk else "-"

    @admin.display(description="Certified before %")
    def previous_display(self, obj):
        return f"{obj.previous_percent}" if obj.pk else "-"

    @admin.display(description="Value to date")
    def value_display(self, obj):
        return f"{obj.value_to_date:,.2f}" if obj.pk else "-"

    def has_add_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and (
            obj is None or obj.is_editable
        )


@admin.register(SubcontractApplication)
class SubcontractApplicationAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = (
        "application_number", "subcontract", "sequence", "period_end",
        "status", "payable_display", "payment_status",
    )
    list_filter = ("status",)
    search_fields = (
        "application_number", "invoice_number", "subcontract__subcontract_number",
        "subcontract__subcontractor__name",
    )
    inlines = [ApplicationLineInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "application_number", "sequence", "status", "submitted_by",
            "submitted_at", "decided_by", "decided_at", "decision_comment",
            "approval_history", "valuation_summary", "payment_summary", "cost_entry",
        )
        if obj is None:
            return base
        fixed = base + ("subcontract",)
        if not obj.is_editable:
            return fixed + (
                "period_end", "invoice_number", "invoice_date", "deductions",
                "deductions_note", "retention_released", "remarks",
            )
        return fixed

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        allowed = projects_for_user(request.user).values("pk")
        return qs.filter(subcontract__project__in=allowed)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "subcontract":
            allowed = projects_for_user(request.user).values("pk")
            kwargs["queryset"] = Subcontract.objects.filter(
                status__in=["approved", "completed", "terminated"],
                project__in=allowed,
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Amount payable")
    def payable_display(self, obj):
        return f"{obj.figures()['amount_payable']:,.2f}"

    @admin.display(description="Valuation summary")
    def valuation_summary(self, obj):
        if not obj.pk:
            return "Save the application first. The milestone rows will then appear."
        f = obj.figures()
        sub = obj.subcontract
        rows = [
            ("Gross value to date", f["gross_to_date"]),
            ("Work this period", f["work_this_period"]),
            (f"Less retention ({sub.retention_percent}%)", f["retention_this_period"]),
            ("Less deductions", obj.deductions),
            ("Add retention released", obj.retention_released),
            (f"VAT ({sub.vat_percent}%)", f["vat_amount"]),
            (f"Less withholding tax ({sub.withholding_tax_percent}%)", f["withholding_tax_amount"]),
            ("AMOUNT PAYABLE", f["amount_payable"]),
            ("Cost charged to the project (excl. VAT)", f["cost_amount"]),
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

    @admin.display(description="Payments")
    def payment_summary(self, obj):
        if not obj.pk or obj.status != "approved":
            return "-"
        return (
            f"Paid {obj.paid_total:,.2f} of {obj.amount_payable:,.2f}; "
            f"balance {obj.balance:,.2f} ({obj.payment_status})"
        )


@admin.register(SubcontractPayment)
class SubcontractPaymentAdmin(AuditedAdmin):
    list_display = ("payment_date", "application", "amount", "method", "reference")
    list_filter = ("method",)
    date_hierarchy = "payment_date"
    search_fields = ("reference", "application__application_number")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "application":
            open_ids = [
                a.pk for a in SubcontractApplication.objects.filter(status="approved")
                if a.balance > 0
            ]
            kwargs["queryset"] = SubcontractApplication.objects.filter(pk__in=open_ids)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def has_change_permission(self, request, obj=None):
        return obj is None and super().has_change_permission(request, obj)

    def has_delete_permission(self, request, obj=None):
        return False