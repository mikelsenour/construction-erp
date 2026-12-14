from django.contrib import admin, messages

from core.admin import AuditedAdmin
from projects.access import projects_for_user

from .models import (
    Equipment, EquipmentAllocation, EquipmentError, EquipmentUsage, MaintenanceRecord,
)


def _run(model_admin, request, queryset, method, done_text):
    done = 0
    for obj in queryset:
        try:
            getattr(obj, method)(request.user)
        except EquipmentError as exc:
            model_admin.message_user(request, f"{obj}: {exc}", messages.ERROR)
        else:
            done += 1
    if done:
        model_admin.message_user(request, f"{done} record(s) {done_text}.", messages.SUCCESS)


class AllocationInline(admin.TabularInline):
    model = EquipmentAllocation
    extra = 0
    fields = ("project", "quantity", "operator", "start_date", "end_date", "notes")

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


class MaintenanceInline(admin.TabularInline):
    model = MaintenanceRecord
    extra = 0
    fields = (
        "kind", "units_affected", "record_date", "description", "spare_parts", "cost",
        "downtime_hours", "performed_by", "next_due_date", "status",
    )


@admin.register(Equipment)
class EquipmentAdmin(AuditedAdmin):
    list_display = (
        "equipment_number", "name", "equipment_type", "ownership", "status",
        "quantity", "units_available", "allocation_summary", "service_flag", "insurance_flag",
    )
    list_filter = ("equipment_type", "ownership", "status")
    search_fields = ("equipment_number", "name", "registration_number")
    readonly_fields = AuditedAdmin.readonly_fields + (
        "equipment_number", "status", "hire_summary",
    )
    inlines = [AllocationInline, MaintenanceInline]
    actions = ["out_action", "in_action"]

    @admin.display(description="Units free")
    def units_available(self, obj):
        return obj.units_available

    @admin.display(description="Service overdue", boolean=True)
    def service_flag(self, obj):
        return obj.service_overdue

    @admin.display(description="Insurance expired", boolean=True)
    def insurance_flag(self, obj):
        return obj.insurance_expired

    @admin.display(description="Hire to date")
    def hire_summary(self, obj):
        if not obj.pk or obj.ownership != "hired":
            return "-"
        return (
            f"{obj.hire_days} day(s) x {obj.quantity} unit(s) at {obj.hire_rate:,.2f} "
            f"= {obj.hire_charge:,.2f}"
        )

    @admin.action(description="Take out of service", permissions=["change"])
    def out_action(self, request, queryset):
        _run(self, request, queryset, "set_out_of_service", "taken out of service")

    @admin.action(description="Return to service", permissions=["change"])
    def in_action(self, request, queryset):
        _run(self, request, queryset, "return_to_service", "returned to service")


@admin.register(EquipmentAllocation)
class EquipmentAllocationAdmin(AuditedAdmin):
    list_display = ("equipment", "project", "quantity", "operator", "start_date", "end_date", "is_open")
    list_filter = ("equipment__equipment_type",)
    search_fields = ("equipment__name", "equipment__equipment_number", "project__project_number")
    actions = ["release_action"]

    def get_readonly_fields(self, request, obj=None):
        if obj:
            return AuditedAdmin.readonly_fields + ("equipment", "project")
        return AuditedAdmin.readonly_fields

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        elif db_field.name == "equipment":
            free = [e.pk for e in Equipment.objects.exclude(status="out") if e.units_available > 0]
            kwargs["queryset"] = Equipment.objects.filter(pk__in=free)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="On the project now", boolean=True)
    def is_open(self, obj):
        return obj.is_open

    @admin.action(description="Return the equipment (end allocation today)", permissions=["change"])
    def release_action(self, request, queryset):
        _run(self, request, queryset, "release", "released")


@admin.register(EquipmentUsage)
class EquipmentUsageAdmin(AuditedAdmin):
    list_display = (
        "usage_date", "equipment", "project", "hours_used", "units_used", "fuel_litres",
        "operator", "cost_display", "posted",
    )
    date_hierarchy = "usage_date"
    search_fields = ("equipment__name", "project__project_number", "operator")
    actions = ["post_cost_action"]

    def get_readonly_fields(self, request, obj=None):
        if obj and obj.cost_entry_id:
            return AuditedAdmin.readonly_fields + (
                "equipment", "project", "usage_date", "hours_used", "fuel_litres",
                "operator", "remarks",
            )
        return AuditedAdmin.readonly_fields

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.filter(project__in=projects_for_user(request.user).values("pk"))

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "project":
            kwargs["queryset"] = projects_for_user(request.user).filter(status="active")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    @admin.display(description="Cost")
    def cost_display(self, obj):
        return f"{obj.cost:,.2f}"

    @admin.display(description="Posted to project", boolean=True)
    def posted(self, obj):
        return obj.cost_entry_id is not None

    def has_post_cost_permission(self, request):
        return request.user.has_perm("equipment.post_equipmentusage_cost")

    @admin.action(description="Post the cost to the project cost report", permissions=["post_cost"])
    def post_cost_action(self, request, queryset):
        _run(self, request, queryset, "post_cost", "posted to the project")