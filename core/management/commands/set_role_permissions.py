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
        "inventory.view_goodsreceivednote", "inventory.view_grnline",
        "inventory.view_supplierclaim",
        "planning.view_projectphase", "planning.view_activity",
        "sitework.view_sitediary", "sitework.view_diaryprogressline",
        "sitework.view_diarylabourline", "sitework.view_diaryequipmentline",
        "sitework.view_diaryphoto",
        "costcontrol.view_projectbudget", "costcontrol.view_budgetline",
        "costcontrol.view_costentry", "costcontrol.approve_projectbudget",
        "subcontractors.view_subcontractor", "subcontractors.view_subcontractordocument",
        "subcontractors.view_subcontract", "subcontractors.view_subcontractmilestone",
        "subcontractors.view_subcontractvariation",
        "subcontractors.view_subcontractorevaluation",
        "subcontractors.approve_subcontract",
        "subcontractors.approve_subcontractvariation",
        "subcontractors.close_subcontract",
        "subcontractors.view_subcontractapplication", "subcontractors.view_applicationline",
        "subcontractors.view_subcontractpayment",
        "subcontractors.approve_subcontractapplication",
        "contracts.view_clientcontract", "contracts.view_contractobligation",
        "contracts.view_contractnotice", "contracts.view_clientvariation",
        "contracts.view_variationdocument",
        "contracts.approve_clientcontract", "contracts.approve_clientvariation",
        "contracts.view_clientapplication", "contracts.view_applicationboqline",
        "contracts.view_applicationvariationline",
        "contracts.approve_clientapplication",
        "contracts.view_clientinvoice", "contracts.view_clientreceipt",
        "contracts.view_clientcreditnote", "contracts.approve_clientcreditnote",
        "safety.view_siteworker", "safety.view_dailysafetyrecord",
        "safety.view_headcountline", "safety.view_treatmentline",
        "safety.view_workerabsence",
        "safety.view_incident", "safety.close_incident",
        "safety.view_incidentaction", "safety.view_incidentattachment",
        "costcontrol.view_projectbudget", "inventory.view_stockbalance",
        "inventory.view_store",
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
        "inventory.view_goodsreceivednote", "inventory.view_grnline",
        "inventory.view_supplierclaim",
        "planning.view_projectphase", "planning.add_projectphase",
        "planning.change_projectphase",
        "planning.view_activity", "planning.add_activity",
        "planning.change_activity", "planning.set_baseline",
        "sitework.view_sitediary", "sitework.add_sitediary",
        "sitework.change_sitediary", "sitework.approve_sitediary",
        "sitework.view_diaryprogressline", "sitework.view_diarylabourline",
        "sitework.view_diaryequipmentline", "sitework.view_diaryphoto",
        "costcontrol.view_projectbudget", "costcontrol.view_budgetline",
        "costcontrol.view_costentry",
        "subcontractors.view_subcontractor", "subcontractors.add_subcontractor",
        "subcontractors.change_subcontractor",
        "subcontractors.view_subcontractordocument",
        "subcontractors.add_subcontractordocument",
        "subcontractors.change_subcontractordocument",
        "subcontractors.delete_subcontractordocument",
        "subcontractors.view_subcontract", "subcontractors.add_subcontract",
        "subcontractors.change_subcontract",
        "subcontractors.view_subcontractmilestone",
        "subcontractors.add_subcontractmilestone",
        "subcontractors.change_subcontractmilestone",
        "subcontractors.delete_subcontractmilestone",
        "subcontractors.view_subcontractvariation",
        "subcontractors.add_subcontractvariation",
        "subcontractors.change_subcontractvariation",
        "subcontractors.view_subcontractorevaluation",
        "subcontractors.add_subcontractorevaluation",
        "subcontractors.change_subcontractorevaluation",
        "subcontractors.view_subcontractapplication",
        "subcontractors.add_subcontractapplication",
        "subcontractors.change_subcontractapplication",
        "subcontractors.view_applicationline", "subcontractors.change_applicationline",
        "subcontractors.view_subcontractpayment",
        "subcontractors.close_subcontract",
        "contracts.view_clientcontract", "contracts.add_clientcontract",
        "contracts.change_clientcontract",
        "contracts.view_contractobligation", "contracts.add_contractobligation",
        "contracts.change_contractobligation", "contracts.delete_contractobligation",
        "contracts.view_contractnotice", "contracts.add_contractnotice",
        "contracts.change_contractnotice",
        "contracts.view_clientvariation", "contracts.add_clientvariation",
        "contracts.change_clientvariation",
        "contracts.view_variationdocument", "contracts.add_variationdocument",
        "contracts.change_variationdocument", "contracts.delete_variationdocument",
        "contracts.view_clientapplication", "contracts.add_clientapplication",
        "contracts.change_clientapplication", "contracts.certify_clientapplication",
        "contracts.view_applicationboqline", "contracts.change_applicationboqline",
        "contracts.view_applicationvariationline",
        "contracts.change_applicationvariationline",
        "contracts.view_clientinvoice", "contracts.view_clientreceipt",
        "contracts.view_clientcreditnote",
        "safety.view_siteworker", "safety.view_dailysafetyrecord",
        "safety.view_headcountline", "safety.view_treatmentline",
        "safety.view_workerabsence",
        "safety.view_incident", "safety.view_incidentaction",
        "safety.view_incidentattachment",
    ],
    "Quantity Surveyor": [
        "projects.view_project",
        "boq.view_boq", "boq.add_boq", "boq.change_boq",
        "boq.view_boqsection", "boq.add_boqsection",
        "boq.change_boqsection", "boq.delete_boqsection",
        "boq.view_boqitem", "boq.add_boqitem",
        "boq.change_boqitem", "boq.delete_boqitem",
        "planning.view_projectphase", "planning.view_activity",
        "costcontrol.view_projectbudget", "costcontrol.add_projectbudget",
        "costcontrol.change_projectbudget",
        "costcontrol.view_budgetline", "costcontrol.add_budgetline",
        "costcontrol.change_budgetline", "costcontrol.delete_budgetline",
        "costcontrol.view_costentry",
        "costcontrol.add_costentry",
        "subcontractors.view_subcontractor", "subcontractors.add_subcontractor",
        "subcontractors.change_subcontractor",
        "subcontractors.view_subcontractordocument",
        "subcontractors.add_subcontractordocument",
        "subcontractors.change_subcontractordocument",
        "subcontractors.delete_subcontractordocument",
        "subcontractors.view_subcontract", "subcontractors.add_subcontract",
        "subcontractors.change_subcontract",
        "subcontractors.view_subcontractmilestone",
        "subcontractors.add_subcontractmilestone",
        "subcontractors.change_subcontractmilestone",
        "subcontractors.delete_subcontractmilestone",
        "subcontractors.view_subcontractvariation",
        "subcontractors.add_subcontractvariation",
        "subcontractors.change_subcontractvariation",
        "subcontractors.view_subcontractorevaluation",
        "subcontractors.add_subcontractorevaluation",
        "subcontractors.change_subcontractorevaluation",
        "subcontractors.view_subcontractapplication",
        "subcontractors.add_subcontractapplication",
        "subcontractors.change_subcontractapplication",
        "subcontractors.view_applicationline", "subcontractors.change_applicationline",
        "subcontractors.view_subcontractpayment",
        "contracts.view_clientcontract", "contracts.add_clientcontract",
        "contracts.change_clientcontract",
        "contracts.view_contractobligation", "contracts.add_contractobligation",
        "contracts.change_contractobligation", "contracts.delete_contractobligation",
        "contracts.view_contractnotice", "contracts.add_contractnotice",
        "contracts.change_contractnotice",
        "contracts.view_clientvariation", "contracts.add_clientvariation",
        "contracts.change_clientvariation",
        "contracts.view_variationdocument", "contracts.add_variationdocument",
        "contracts.change_variationdocument", "contracts.delete_variationdocument",
        "contracts.view_clientapplication", "contracts.add_clientapplication",
        "contracts.change_clientapplication", "contracts.certify_clientapplication",
        "contracts.view_applicationboqline", "contracts.change_applicationboqline",
        "contracts.view_applicationvariationline",
        "contracts.change_applicationvariationline",
        "contracts.view_clientinvoice", "contracts.view_clientreceipt",
        "contracts.view_clientcreditnote",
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
        "inventory.view_goodsreceivednote", "inventory.view_grnline",
        "inventory.view_supplierclaim", "inventory.change_supplierclaim",
        "subcontractors.view_subcontractor", "subcontractors.add_subcontractor",
        "subcontractors.change_subcontractor",
        "subcontractors.view_subcontractordocument",
        "subcontractors.add_subcontractordocument",
        "subcontractors.change_subcontractordocument",
        "subcontractors.delete_subcontractordocument",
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
        "inventory.view_goodsreceivednote", "inventory.add_goodsreceivednote",
        "inventory.change_goodsreceivednote", "inventory.post_goodsreceivednote",
        "inventory.view_grnline", "inventory.change_grnline",
        "inventory.view_supplierclaim",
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
        "inventory.view_goodsreceivednote", "inventory.view_grnline",
        "inventory.view_supplierclaim",
        "planning.view_projectphase", "planning.view_activity",
        "costcontrol.view_projectbudget", "costcontrol.view_budgetline",
        "costcontrol.view_costentry", "costcontrol.add_costentry",
        "subcontractors.view_subcontractor", "subcontractors.view_subcontract",
        "subcontractors.view_subcontractmilestone",
        "subcontractors.view_subcontractvariation",
        "subcontractors.view_subcontractorbankaccount",
        "subcontractors.add_subcontractorbankaccount",
        "subcontractors.change_subcontractorbankaccount",
        "subcontractors.view_subcontractapplication", "subcontractors.view_applicationline",
        "subcontractors.view_subcontractpayment", "subcontractors.add_subcontractpayment",
        "contracts.view_clientcontract", "contracts.view_clientvariation",
        "contracts.view_contractnotice",
        "contracts.view_clientapplication", "contracts.view_applicationboqline",
        "contracts.view_applicationvariationline",
        "contracts.view_clientinvoice", "contracts.add_clientinvoice",
        "contracts.raise_clientinvoice",
        "contracts.view_clientreceipt", "contracts.add_clientreceipt",
        "contracts.view_clientcreditnote", "contracts.add_clientcreditnote",
        "contracts.change_clientcreditnote",
        "clients.view_client",
        "safety.view_incident", "safety.post_incident_cost",
        "safety.view_incidentaction",
    ],
    "Site Engineer / Supervisor": [
        "projects.view_project",
        "requisitions.view_requisition", "requisitions.add_requisition",
        "requisitions.change_requisition",
        "requisitions.view_requisitionline", "requisitions.add_requisitionline",
        "requisitions.change_requisitionline", "requisitions.delete_requisitionline",
        "catalogue.view_material", "catalogue.view_unit",
        "catalogue.view_materialcategory",
        "planning.view_projectphase", "planning.view_activity",
        "planning.view_activity",
        "sitework.view_sitediary", "sitework.add_sitediary", "sitework.change_sitediary",
        "sitework.view_diaryprogressline", "sitework.add_diaryprogressline",
        "sitework.change_diaryprogressline", "sitework.delete_diaryprogressline",
        "sitework.view_diarylabourline", "sitework.add_diarylabourline",
        "sitework.change_diarylabourline", "sitework.delete_diarylabourline",
        "sitework.view_diaryequipmentline", "sitework.add_diaryequipmentline",
        "sitework.change_diaryequipmentline", "sitework.delete_diaryequipmentline",
        "sitework.view_diaryphoto", "sitework.add_diaryphoto",
        "sitework.change_diaryphoto", "sitework.delete_diaryphoto",
        "subcontractors.view_subcontractor", "subcontractors.view_subcontract",
        "safety.view_siteworker", "safety.add_siteworker",
        "safety.view_dailysafetyrecord", "safety.add_dailysafetyrecord",
        "safety.change_dailysafetyrecord",
        "safety.view_headcountline", "safety.change_headcountline",
        "safety.view_treatmentline", "safety.add_treatmentline",
        "safety.change_treatmentline",
        "safety.view_workerabsence", "safety.add_workerabsence",
        "safety.view_incident", "safety.add_incident",
        "safety.view_incidentaction", "safety.view_incidentattachment",
        "safety.add_incidentattachment",
    ],
    "Health and Safety Officer": [
        "projects.view_project",
        "safety.view_siteworker", "safety.add_siteworker", "safety.change_siteworker",
        "safety.view_dailysafetyrecord", "safety.add_dailysafetyrecord",
        "safety.change_dailysafetyrecord",
        "safety.view_headcountline", "safety.change_headcountline",
        "safety.view_treatmentline", "safety.add_treatmentline",
        "safety.change_treatmentline", "safety.delete_treatmentline",
        "safety.view_workerabsence", "safety.add_workerabsence",
        "safety.change_workerabsence",
        "subcontractors.view_subcontractor",
        "safety.view_incident", "safety.add_incident", "safety.change_incident",
        "safety.close_incident",
        "safety.view_incidentaction", "safety.add_incidentaction",
        "safety.change_incidentaction", "safety.delete_incidentaction",
        "safety.view_incidentattachment", "safety.add_incidentattachment",
        "safety.change_incidentattachment", "safety.delete_incidentattachment",
        "inventory.view_stockbalance", "inventory.view_store",
        "catalogue.view_material", "catalogue.view_materialcategory",
        "costcontrol.view_projectbudget",
    ],
    "HR Officer": [
        "safety.view_siteworker", "safety.add_siteworker", "safety.change_siteworker",
        "safety.view_workerabsence", "safety.add_workerabsence",
        "safety.change_workerabsence",
        "safety.view_incident", "safety.view_incidentaction",
        "safety.view_incidentattachment",
    ],

}

def perms(app, models, actions="view add change delete"):
    return [f"{app}.{a}_{m}" for m in models.split() for a in actions.split()]


def grant(role, items):
    ROLE_PERMISSIONS.setdefault(role, []).extend(items)


QC = "inspectionrequest inspectionattachment materialtest nonconformance ncrattachment"
for role in ("Quality Control Officer",):
    grant(role, perms("quality", QC) + [
        "quality.decide_inspection", "quality.close_ncr",
        "projects.view_project", "planning.view_activity",
    ])
for role in ("Site Engineer / Supervisor",):
    grant(role, perms("quality", "inspectionrequest inspectionattachment", "view add change")
          + perms("quality", "materialtest ncrattachment", "view add")
          + perms("quality", "nonconformance", "view add change"))
for role in ("Project Manager", "Managing Director", "Quantity Surveyor",
             "Health and Safety Officer"):
    grant(role, perms("quality", QC, "view"))

EQ = "equipment equipmentallocation equipmentusage maintenancerecord"
grant("Project Manager", perms("equipment", EQ, "view add change"))
grant("Site Engineer / Supervisor",
      perms("equipment", "equipment equipmentallocation maintenancerecord", "view")
      + perms("equipment", "equipmentusage", "view add change"))
grant("Procurement Officer", perms("equipment", "equipment maintenancerecord equipmentallocation", "view add change"))
grant("Accountant / Finance Officer", perms("equipment", EQ, "view") + ["equipment.post_equipmentusage_cost"])
grant("Managing Director", perms("equipment", EQ, "view"))
HR_ALL = ("employee employeebankaccount employeeallowance employeededuction "
          "employeedocument leaverecord dailyattendance attendanceline "
          "payrollrun payrolladjustment payslip statutoryruleset payeband")
grant("HR Officer", perms("hr", HR_ALL) + [
    "hr.view_payslip",
    "projects.view_project",
])
grant("Managing Director", perms("hr", "employee leaverecord dailyattendance payrollrun payslip statutoryruleset payeband", "view") + [
    "hr.approve_payrollrun", "hr.approve_leaverecord", "hr.verify_ruleset",
])
grant("Accountant / Finance Officer", perms("hr", "payrollrun payslip statutoryruleset payeband employee", "view") + [
    "hr.record_payroll_payment", "hr.verify_ruleset",
])
for role in ("Project Manager", "Site Engineer / Supervisor"):
    grant(role, perms("hr", "dailyattendance attendanceline", "view add change")
          + ["hr.approve_dailyattendance"] * (role == "Project Manager")
          + ["hr.view_employee"] * 0)
grant("Project Manager", ["hr.approve_leaverecord"] + perms("hr", "leaverecord", "view"))
ACC = ("account accountingperiod journalentry journalline supplierinvoice "
       "supplierpayment cashbookentry")
grant("Accountant / Finance Officer", perms("accounting", ACC, "view") + perms(
    "accounting", "journalentry supplierinvoice", "add change") + perms(
    "accounting", "supplierpayment cashbookentry", "add") + perms(
    "accounting", "account", "add change") + [
    "accounting.post_to_ledger", "accounting.reconcile_journalline",
    "accounting.reverse_journalentry",
])
grant("Managing Director", perms("accounting", ACC, "view") + [
    "accounting.approve_journalentry", "accounting.approve_supplierinvoice",
    "accounting.close_accountingperiod", "accounting.reopen_accountingperiod",
    "accounting.reverse_journalentry",
])
grant("Procurement Officer", perms("accounting", "supplierinvoice", "view add change"))
grant("Project Manager", perms("accounting", "supplierinvoice", "view"))

DOCS = "document documentrevision"
for role in ("Project Manager", "Quantity Surveyor", "Architect / Design Coordinator"):
    grant(role, perms("documents", DOCS, "view add change"))
for role in ("Managing Director", "Project Manager"):
    grant(role, ["documents.approve_documentrevision"])
for role in ("Site Engineer / Supervisor", "Procurement Officer", "Storekeeper",
             "Quality Control Officer", "Health and Safety Officer"):
    grant(role, perms("documents", DOCS, "view"))
for role in ("Managing Director", "Accountant / Finance Officer", "Project Manager"):
    grant(role, ["documents.view_confidential_document"])

ALL_ROLES = [
    "Managing Director", "Project Manager", "Site Engineer / Supervisor", "Quantity Surveyor",
    "Architect / Design Coordinator", "Procurement Officer", "Storekeeper",
    "Accountant / Finance Officer", "HR Officer", "Health and Safety Officer",
    "Quality Control Officer",
]
for role in ALL_ROLES:
    grant(role, perms("workflow", "task taskcomment taskattachment", "view add change")
          + perms("workflow", "notification", "view change delete"))
for role in ("Managing Director", "Accountant / Finance Officer"):
    grant(role, ["workflow.manage_all_tasks", "workflow.run_alerts", "workflow.send_messages",
                 "workflow.view_outboundmessage", "workflow.view_messagetemplate",
                 "workflow.change_messagetemplate"])

# The Managing Director can view every record, which lets every report open
from django.apps import apps

_skip = {"auth", "contenttypes", "sessions", "admin"}
for _model in apps.get_models():
    if _model._meta.app_label in _skip or _model._meta.model_name.startswith("historical"):
        continue
    grant("Managing Director", [f"{_model._meta.app_label}.view_{_model._meta.model_name}"])

HAND = "projecthandover handoverdefect handoverchecklistitem handovermeeting finalaccount"
for role in ("Project Manager", "Quantity Surveyor"):
    grant(role, perms("handover", HAND, "view add change"))
grant("Quality Control Officer", perms("handover", "projecthandover handoverdefect handoverchecklistitem", "view")
      + ["handover.change_handoverdefect", "handover.verify_defect"])
grant("Site Engineer / Supervisor", perms("handover", "projecthandover handoverdefect", "view")
      + ["handover.change_handoverdefect"])
grant("Managing Director", ["handover.approve_projecthandover", "handover.approve_finalaccount",
                            "handover.close_project", "handover.waive_defect", "handover.verify_defect"])
grant("Project Manager", ["handover.waive_defect"])
for role in ("Accountant / Finance Officer", "Health and Safety Officer"):
    grant(role, perms("handover", "projecthandover finalaccount", "view"))
class Command(BaseCommand):
    help = "Assign permissions to the standard roles (safe to repeat)."

    def handle(self, *args, **options):
        missing = []
        for group_name, codes in ROLE_PERMISSIONS.items():
            try:
                group = Group.objects.get(name=group_name)
            except Group.DoesNotExist:
                missing.append(f"group '{group_name}'")
                continue
            selected = []
            for code in dict.fromkeys(codes):  # removes duplicates, keeps the order
                app_label, codename = code.split(".")
                found = Permission.objects.filter(
                    content_type__app_label=app_label, codename=codename
                ).first()
                if found is None:
                    missing.append(f"{group_name}: {code}")
                else:
                    selected.append(found)
            group.permissions.set(selected)
            self.stdout.write(f"{group_name}: {len(selected)} permissions set")
        if missing:
            self.stdout.write("These could not be found (check the spelling, or run migrate):")
            for item in missing:
                self.stdout.write(f"  {item}")