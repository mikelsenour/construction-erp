from django.core.management.base import BaseCommand

from accounting.models import Account

# code, name, type, role, is_bank, allow_manual
ACCOUNTS = [
    ("1000", "Cash on hand", "asset", "cash", False, True),
    ("1010", "Main bank account", "asset", "bank", True, True),
    ("1020", "Mobile money account", "asset", "mobile", True, True),
    ("1100", "Accounts receivable", "asset", "receivable", False, False),
    ("1110", "Retention receivable", "asset", "retention_receivable", False, False),
    ("1120", "Withholding tax credits", "asset", "wht_receivable", False, True),
    ("1130", "VAT input recoverable", "asset", "vat_input", False, True),
    ("1200", "Inventory", "asset", "inventory", False, False),
    ("1210", "Inventory in transit", "asset", "inventory_transit", False, False),
    ("1500", "Plant, equipment and vehicles", "asset", None, False, True),
    ("2000", "Accounts payable: suppliers", "liability", "payable_supplier", False, False),
    ("2010", "Accounts payable: subcontractors", "liability", "payable_subcontract", False, False),
    ("2020", "Goods received not invoiced", "liability", "grni", False, False),
    ("2030", "Retention payable", "liability", "retention_payable", False, False),
    ("2100", "VAT output payable", "liability", "vat_output", False, True),
    ("2110", "PAYE payable", "liability", "paye_payable", False, True),
    ("2120", "NSSF payable", "liability", "nssf_payable", False, True),
    ("2130", "SHIF payable", "liability", "shif_payable", False, True),
    ("2140", "Housing levy payable", "liability", "housing_payable", False, True),
    ("2150", "NITA payable", "liability", "nita_payable", False, True),
    ("2160", "Net salaries payable", "liability", "net_pay_payable", False, False),
    ("2170", "Other payroll deductions payable", "liability", "other_deductions_payable", False, True),
    ("2180", "Withholding tax payable", "liability", "wht_payable", False, True),
    ("2200", "Loans and other liabilities", "liability", None, False, True),
    ("3000", "Share capital", "equity", None, False, True),
    ("3100", "Retained earnings", "equity", None, False, True),
    ("3200", "Opening balance equity", "equity", "opening_equity", False, True),
    ("4000", "Contract revenue", "income", "revenue", False, True),
    ("4100", "Other income", "income", None, False, True),
    ("5000", "Materials cost", "expense", "materials_expense", False, True),
    ("5010", "Health and safety cost", "expense", "safety_expense", False, True),
    ("5100", "Labour cost", "expense", "labour_expense", False, True),
    ("5200", "Subcontractor cost", "expense", "subcontract_expense", False, True),
    ("5300", "Equipment and plant cost", "expense", None, False, True),
    ("5400", "Site overheads", "expense", None, False, True),
    ("5900", "Stock adjustments and losses", "expense", "stock_adjustment", False, True),
    ("6000", "General and administrative expenses", "expense", None, False, True),
    ("6100", "Bank charges and interest", "expense", None, False, True),
    ("6200", "Depreciation", "expense", None, False, True),
]


class Command(BaseCommand):
    help = "Create the starting chart of accounts (safe to repeat)."

    def handle(self, *args, **options):
        created = 0
        for code, name, kind, role, is_bank, allow_manual in ACCOUNTS:
            _, was_created = Account.objects.get_or_create(
                code=code,
                defaults=dict(
                    name=name, account_type=kind, role=role,
                    is_bank=is_bank, allow_manual=allow_manual,
                ),
            )
            created += was_created
        self.stdout.write(f"Accounts created: {created}. Total: {Account.objects.count()}.")