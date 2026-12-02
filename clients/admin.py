from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Client


@admin.register(Client)
class ClientAdmin(AuditedAdmin):
    list_display = ("client_number", "name", "client_type", "phone", "email", "status")
    list_filter = ("client_type", "status")
    search_fields = ("client_number", "name", "contact_person", "kra_pin", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("client_number",)