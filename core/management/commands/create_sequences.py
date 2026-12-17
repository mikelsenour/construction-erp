from django.core.management.base import BaseCommand

from core.models import DocumentSequence

SEQUENCES = [
    ("CLT", "Client"),
    ("PRJ", "Project"),
    ("CON", "Contract"),
    ("BOQ", "Bill of quantities"),
    ("VAR", "Variation"),
    ("SUP", "Supplier"),
    ("REQ", "Material requisition"),
    ("RFQ", "Request for quotation"),
    ("LPO", "Purchase order"),
    ("GRN", "Goods received note"),
    ("MIN", "Material issue note"),
    ("INV", "Client invoice"),
    ("SI", "Site instruction"),
    ("NCR", "Non-conformance report"),
    ("IPC", "Interim payment certificate"),
    ("MAT", "Material"),
    ("ADJ", "Stock adjustment"),
    ("TRF", "Store transfer"),
    ("RTN", "Material return"),
    ("DSD", "Daily site diary"),
    ("BUD", "Project budget"),
    ("SUB", "Subcontractor"),
    ("SCT", "Subcontract"),
    ("SVR", "Subcontract variation"),
    ("SPA", "Subcontract payment application"),
    ("RCT", "Client receipt"),
    ("CRN", "Client credit note"),
    ("WRK", "Site worker"),
    ("INC", "Incident"),
    ("IRQ", "Inspection request"),
    ("EQP", "Equipment"),
    ("DOC", "Document"),
    ("EMP", "Employee"),
    ("PAY", "Payroll run"),
    ("JNL", "Journal entry"),
    ("SIN", "Supplier invoice (internal number)"),
    ("CBK", "Cash book entry"),
    ("TSK", "Task")
]


NO_YEAR = {"MAT"}
class Command(BaseCommand):
    help = "Create the standard document number sequences (safe to repeat)."

    def handle(self, *args, **options):
        for code, name in SEQUENCES:
            _, created = DocumentSequence.objects.get_or_create(
                code=code,
                defaults={
                    "name": name,
                    "prefix": code,
                    "include_year": code not in NO_YEAR,
                    "reset_yearly": code not in NO_YEAR,
                },
            )