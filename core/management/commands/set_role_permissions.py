from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

# Add to this list as we build each module.
ROLE_PERMISSIONS = {
    "Managing Director": [
        "projects.view_project", "projects.change_project",
        "projects.view_projectmember",
        "clients.view_client",
        "accounts.view_user",
        "boq.view_boq",
        "boq.view_boqsection",
        "boq.view_boqitem",
        "boq.approve_boq",
        "requisitions.view_requisition", "requisitions.view_requisitionline",
        "requisitions.approve_requisition",
        "inventory.view_store", "inventory.view_stockbalance",
        "inventory.view_stockmovement", "inventory.view_stockadjustment",
        "inventory.view_adjustmentline", "inventory.approve_stockadjustment",
        "inventory.view_materialissue", "inventory.view_materialissueline",
        "inventory.view_storetransfer", "inventory.view_transferline",
        "inventory.view_materialreturn", "inventory.view_returnline",
        "procurement.view_rfq", "procurement.view_rfqline",
        "procurement.view_rfqsupplier", "procurement.view_quotation",
        "procurement.view_quotationline", "procurement.approve_rfq",
        "procurement.view_purchaseorder", "procurement.view_poline",
        "procurement.approve_purchaseorder", "procurement.cancel_purchaseorder",
    ],
    "Project Manager": [
        "projects.view_project", "projects.add_project", "projects.change_project",
        "projects.view_projectmember", "projects.add_projectmember",
        "projects.change_projectmember", "projects.delete_projectmember",
        "clients.view_client",
        "accounts.view_user",
        "boq.view_boq",
        "boq.view_boqsection",
        "boq.view_boqitem",
        "requisitions.view_requisition", "requisitions.add_requisition",
        "requisitions.change_requisition", "requisitions.approve_requisition",
        "requisitions.view_requisitionline", "requisitions.add_requisitionline",
        "requisitions.change_requisitionline", "requisitions.delete_requisitionline",
        "catalogue.view_material", "catalogue.view_unit",
        "catalogue.view_materialcategory",
        "inventory.view_store", "inventory.view_stockbalance",
        "inventory.view_materialissue", "inventory.view_materialissueline",
        "inventory.view_storetransfer", "inventory.view_transferline",
        "inventory.view_materialreturn", "inventory.view_returnline",
        "procurement.view_purchaseorder", "procurement.view_poline",
    ],
    "Quantity Surveyor": [
        "projects.view_project",
        "boq.view_boq", "boq.add_boq", "boq.change_boq",
        "boq.view_boqsection", "boq.add_boqsection",
        "boq.change_boqsection", "boq.delete_boqsection",
        "boq.view_boqitem", "boq.add_boqitem",
        "boq.change_boqitem", "boq.delete_boqitem",
    ],
    "Procurement Officer": [
        "suppliers.view_supplier", "suppliers.add_supplier",
        "suppliers.change_supplier",
        "catalogue.view_material", "catalogue.add_material",
        "catalogue.change_material",
        "catalogue.view_unit", "catalogue.view_materialcategory",
        "requisitions.view_requisition", "requisitions.view_requisitionline",
        "inventory.view_store", "inventory.view_stockbalance",
        "inventory.view_materialissue", "inventory.view_materialissueline",
        "inventory.view_storetransfer", "inventory.view_transferline",
        "inventory.view_materialreturn", "inventory.view_returnline",
        "procurement.view_rfq", "procurement.add_rfq", "procurement.change_rfq",
        "procurement.view_rfqline", "procurement.add_rfqline",
        "procurement.change_rfqline", "procurement.delete_rfqline",
        "procurement.view_rfqsupplier", "procurement.add_rfqsupplier",
        "procurement.change_rfqsupplier", "procurement.delete_rfqsupplier",
        "procurement.view_quotation", "procurement.add_quotation",
        "procurement.change_quotation",
        "procurement.view_quotationline", "procurement.change_quotationline",
        "procurement.view_purchaseorder", "procurement.add_purchaseorder",
        "procurement.change_purchaseorder", "procurement.issue_purchaseorder",
        "procurement.cancel_purchaseorder",
        "procurement.view_poline", "procurement.add_poline",
        "procurement.change_poline", "procurement.delete_poline",
    ],
    "Storekeeper": [
        "catalogue.view_material", "catalogue.view_unit",
        "catalogue.view_materialcategory",
        "requisitions.view_requisition", "requisitions.view_requisitionline",
        "inventory.view_store", "inventory.view_stockbalance",
        "inventory.view_stockmovement",
        "inventory.view_stockadjustment", "inventory.add_stockadjustment",
        "inventory.change_stockadjustment",
        "inventory.view_adjustmentline", "inventory.add_adjustmentline",
        "inventory.change_adjustmentline", "inventory.delete_adjustmentline",
        "inventory.view_materialissue", "inventory.add_materialissue",
        "inventory.change_materialissue", "inventory.post_materialissue",
        "inventory.view_materialissueline", "inventory.add_materialissueline",
        "inventory.change_materialissueline", "inventory.delete_materialissueline",
        "inventory.view_storetransfer", "inventory.add_storetransfer",
        "inventory.change_storetransfer", "inventory.dispatch_storetransfer",
        "inventory.receive_storetransfer",
        "inventory.view_transferline", "inventory.add_transferline",
        "inventory.change_transferline", "inventory.delete_transferline",
        "inventory.view_materialreturn", "inventory.add_materialreturn",
        "inventory.change_materialreturn", "inventory.post_materialreturn",
        "inventory.view_returnline", "inventory.add_returnline",
        "inventory.change_returnline", "inventory.delete_returnline",
        "procurement.view_purchaseorder", "procurement.view_poline",
    ],
    "Accountant / Finance Officer": [
        "suppliers.view_supplier",
        "suppliers.view_supplierbankaccount",
        "suppliers.add_supplierbankaccount",
        "suppliers.change_supplierbankaccount",
        "inventory.view_stockbalance", "inventory.view_stockmovement",
        "inventory.view_stockadjustment", "inventory.view_adjustmentline",
        "inventory.approve_stockadjustment",
        "inventory.view_materialissue", "inventory.view_materialissueline",
        "inventory.view_storetransfer", "inventory.view_transferline",
        "inventory.view_materialreturn", "inventory.view_returnline",
        "procurement.view_rfq", "procurement.view_rfqline",
        "procurement.view_rfqsupplier", "procurement.view_quotation",
        "procurement.view_quotationline",
        "procurement.view_purchaseorder", "procurement.view_poline",
    ],
    "Site Engineer / Supervisor": [
        "projects.view_project",
        "requisitions.view_requisition", "requisitions.add_requisition",
        "requisitions.change_requisition",
        "requisitions.view_requisitionline", "requisitions.add_requisitionline",
        "requisitions.change_requisitionline", "requisitions.delete_requisitionline",
        "catalogue.view_material", "catalogue.view_unit",
        "catalogue.view_materialcategory",
    ],
}


class Command(BaseCommand):
    help = "Assign permissions to the standard roles (safe to repeat)."

    def handle(self, *args, **options):
        for group_name, codes in ROLE_PERMISSIONS.items():
            group = Group.objects.get(name=group_name)
            perms = []
            for code in codes:
                app_label, codename = code.split(".")
                perms.append(
                    Permission.objects.get(
                        content_type__app_label=app_label, codename=codename
                    )
                )
            group.permissions.set(perms)
            self.stdout.write(f"{group_name}: {len(perms)} permissions set")