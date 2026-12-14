from django.contrib import admin, messages
from django.utils.html import format_html, format_html_join

from core.admin import ApprovalAdminMixin, AuditedAdmin
from projects.access import projects_for_user

from .models import (
    AttendanceLine, DailyAttendance, Employee, EmployeeAllowance, EmployeeBankAccount,
    EmployeeDeduction, EmployeeDocument, LeaveRecord, PayeBand, PayrollAdjustment,
    PayrollError, PayrollRun, Payslip, StatutoryRuleSet,
)


class PayeBandInline(admin.TabularInline):
    model = PayeBand
    extra = 5
    fields = ("lower_bound", "rate")

    def _locked(self, obj):
        return obj is not None and obj.verified

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(StatutoryRuleSet)
class StatutoryRuleSetAdmin(AuditedAdmin):
    list_display = ("name", "effective_from", "personal_relief", "verified", "verified_by")
    inlines = [PayeBandInline]
    actions = ["verify_action"]

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + ("verified", "verified_by", "verified_at")
        if obj and obj.verified:
            editable = tuple(
                f.name for f in StatutoryRuleSet._meta.fields
                if f.editable and not f.primary_key and f.name != "notes"
            )
            return base + editable
        return base

    def has_verify_permission(self, request):
        return request.user.has_perm("hr.verify_ruleset")

    @admin.action(
        description="Mark as verified (confirm the rates against official sources first)",
        permissions=["verify"],
    )
    def verify_action(self, request, queryset):
        for rule in queryset:
            try:
                rule.verify(request.user)
            except PayrollError as exc:
                self.message_user(request, f"{rule}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"{rule} verified.", messages.SUCCESS)


class AllowanceInline(admin.TabularInline):
    model = EmployeeAllowance
    extra = 1
    fields = ("name", "monthly_amount", "taxable", "start_date", "end_date")


class DeductionInline(admin.TabularInline):
    model = EmployeeDeduction
    extra = 1
    fields = ("name", "monthly_amount", "start_date", "end_date")


class EmployeeDocumentInline(admin.TabularInline):
    model = EmployeeDocument
    extra = 1
    fields = ("doc_type", "title", "file", "expiry_date")


class BankInline(admin.TabularInline):
    model = EmployeeBankAccount
    extra = 0
    fields = ("bank_name", "branch", "account_name", "account_number", "mobile_money_number")


@admin.register(Employee)
class EmployeeAdmin(AuditedAdmin):
    list_display = (
        "employee_number", "full_name", "job_title", "level", "employment_type",
        "pay_basis", "current_project", "status", "document_flag",
    )
    list_filter = ("status", "level", "employment_type", "pay_basis")
    search_fields = ("employee_number", "full_name", "id_number", "kra_pin", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("employee_number",)
    inlines = [AllowanceInline, DeductionInline, EmployeeDocumentInline, BankInline]

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "current_project":
            kwargs["queryset"] = projects_for_user(request.user).exclude(
                status__in=["completed", "cancelled"]
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Expired documents", boolean=True)
    def document_flag(self, obj):
        return bool(obj.document_issues())


@admin.register(LeaveRecord)
class LeaveRecordAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("employee", "leave_type", "start_date", "end_date", "days", "status")
    list_filter = ("status", "leave_type")
    date_hierarchy = "start_date"
    search_fields = ("employee__full_name", "employee__employee_number")
    autocomplete_fields = ("employee",)
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history",
        )
        if obj and not obj.is_editable:
            return base + ("employee", "leave_type", "start_date", "end_date", "reason")
        return base


class AttendanceLineInline(admin.TabularInline):
    model = AttendanceLine
    extra = 0
    fields = ("employee", "status", "hours_worked", "overtime_hours", "notes")
    autocomplete_fields = ("employee",)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


@admin.register(DailyAttendance)
class DailyAttendanceAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("project", "date", "line_count", "status")
    list_filter = ("status",)
    date_hierarchy = "date"
    search_fields = ("project__project_number", "project__name")
    inlines = [AttendanceLineInline]
    actions = ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "status", "recorded_by", "submitted_by", "submitted_at", "decided_by",
            "decided_at", "decision_comment", "approval_history",
        )
        return base + (("project", "date") if obj else ())

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def save_model(self, request, obj, form, change):
        if not change:
            obj.recorded_by = request.user
        super().save_model(request, obj, form, change)

    @admin.display(description="People")
    def line_count(self, obj):
        return obj.lines.count()


class AdjustmentInline(admin.TabularInline):
    model = PayrollAdjustment
    extra = 1
    fields = ("employee", "description", "kind", "amount", "taxable")
    autocomplete_fields = ("employee",)

    def _locked(self, obj):
        return obj is not None and not obj.is_editable

    def has_add_permission(self, request, obj=None):
        return super().has_add_permission(request, obj) and not self._locked(obj)

    def has_change_permission(self, request, obj=None):
        return super().has_change_permission(request, obj) and not self._locked(obj)

    def has_delete_permission(self, request, obj=None):
        return super().has_delete_permission(request, obj) and not self._locked(obj)


class PayslipInline(admin.TabularInline):
    model = Payslip
    extra = 0
    can_delete = False
    fields = (
        "employee", "gross_pay", "nssf_employee", "shif", "housing_employee",
        "paye", "other_deductions", "net_pay", "employer_cost", "notes",
    )
    readonly_fields = fields

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PayrollRun)
class PayrollRunAdmin(ApprovalAdminMixin, AuditedAdmin):
    list_display = ("run_number", "period_start", "period_end", "status", "paid_on")
    list_filter = ("status",)
    inlines = [AdjustmentInline, PayslipInline]
    actions = ["generate_action", "paid_action"] + ApprovalAdminMixin.approval_actions

    def get_readonly_fields(self, request, obj=None):
        base = AuditedAdmin.readonly_fields + (
            "run_number", "rule_set", "status", "unallocated_cost", "paid_on", "paid_by",
            "submitted_by", "submitted_at", "decided_by", "decided_at",
            "decision_comment", "approval_history", "summary",
        )
        if obj is None:
            return base + ("payment_reference",)
        fixed = base + ("period_start", "period_end")
        if obj.is_editable:
            return fixed + ("payment_reference",)
        if obj.status == "approved" and not obj.paid_on:
            return fixed + ("title",)
        return fixed + ("title", "payment_reference")

    @admin.display(description="Statutory and payroll summary")
    def summary(self, obj):
        if not obj.pk or not obj.payslips.exists():
            return "-"
        rows = [
            ("Employees paid", f"{obj.payslips.count()}"),
            ("Gross pay", f"{obj.total('gross_pay'):,.2f}"),
            ("PAYE (pay to KRA)", f"{obj.total('paye'):,.2f}"),
            ("NSSF: employee + employer", f"{obj.total('nssf_employee') + obj.total('nssf_employer'):,.2f}"),
            ("SHIF (pay to the Social Health Authority)", f"{obj.total('shif'):,.2f}"),
            ("Housing levy: employee + employer", f"{obj.total('housing_employee') + obj.total('housing_employer'):,.2f}"),
            ("NITA levy", f"{obj.total('nita'):,.2f}"),
            ("Other deductions", f"{obj.total('other_deductions'):,.2f}"),
            ("NET PAY to employees", f"{obj.total('net_pay'):,.2f}"),
            ("Total employer cost", f"{obj.total('employer_cost'):,.2f}"),
            ("Cost not charged to a project", f"{obj.unallocated_cost:,.2f}"),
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

    def has_record_payment_permission(self, request):
        return request.user.has_perm("hr.record_payroll_payment")

    @admin.action(description="Generate the payslips for the selected runs", permissions=["change"])
    def generate_action(self, request, queryset):
        for run in queryset:
            try:
                warnings = run.generate(request.user)
            except PayrollError as exc:
                self.message_user(request, f"{run}: {exc}", messages.ERROR)
                continue
            self.message_user(
                request, f"{run}: {run.payslips.count()} payslip(s) generated.", messages.SUCCESS
            )
            for text in warnings:
                self.message_user(request, f"{run}: {text}", messages.WARNING)

    @admin.action(description="Record as paid (enter the payment reference and save first)",
                  permissions=["record_payment"])
    def paid_action(self, request, queryset):
        for run in queryset:
            try:
                run.mark_paid(request.user)
            except PayrollError as exc:
                self.message_user(request, f"{run}: {exc}", messages.ERROR)
            else:
                self.message_user(request, f"{run} marked as paid.", messages.SUCCESS)