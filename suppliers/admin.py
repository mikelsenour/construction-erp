from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Supplier, SupplierBankAccount


class SupplierBankAccountInline(admin.TabularInline):
    model = SupplierBankAccount
    extra = 0
    fields = (
        "bank_name", "branch", "account_name",
        "account_number", "mobile_money_number",
    )


@admin.register(Supplier)
class SupplierAdmin(AuditedAdmin):
    list_display = (
        "supplier_number", "name", "category", "phone",
        "payment_terms_days", "status",
    )
    list_filter = ("category", "status", "vat_registered")
    search_fields = ("supplier_number", "name", "contact_person", "kra_pin", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("supplier_number",)
    inlines = [SupplierBankAccountInline]


@admin.register(SupplierBankAccount)
class SupplierBankAccountAdmin(AuditedAdmin):
    list_display = ("supplier", "bank_name", "account_name", "account_number")
    search_fields = ("supplier__name", "account_name", "bank_name")
    autocomplete_fields = ("supplier",)