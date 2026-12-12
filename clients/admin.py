from django.contrib import admin

from core.admin import AuditedAdmin

from .models import Client
from django.urls import reverse
from django.utils.html import format_html


@admin.register(Client)
class ClientAdmin(AuditedAdmin):
    list_display = ("client_number", "name", "client_type", "phone", "email", "status","statement_link",)
    list_filter = ("client_type", "status")
    search_fields = ("client_number", "name", "contact_person", "kra_pin", "phone")
    readonly_fields = AuditedAdmin.readonly_fields + ("client_number",)
    @admin.display(description="Account")
    def statement_link(self, obj):
        return format_html(
            '<a href="{}">Statement</a>', reverse("admin:contracts_statement", args=[obj.pk])
        )