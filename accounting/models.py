import calendar
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.db.models import Sum
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from costcontrol.models import MANUAL_CATEGORIES, CostEntry
from procurement.models import PurchaseOrder
from projects.models import Project
from suppliers.models import Supplier

ZERO = Decimal("0")


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class AccountingError(Exception):
    pass


ROLES = [
    ("cash", "Cash on hand"),
    ("bank", "Main bank account"),
    ("mobile", "Mobile money account"),
    ("receivable", "Accounts receivable (clients)"),
    ("retention_receivable", "Retention receivable"),
    ("wht_receivable", "Withholding tax credits receivable"),
    ("vat_input", "VAT input (recoverable)"),
    ("inventory", "Inventory"),
    ("inventory_transit", "Inventory in transit"),
    ("payable_supplier", "Accounts payable (suppliers)"),
    ("payable_subcontract", "Accounts payable (subcontractors)"),
    ("grni", "Goods received not invoiced"),
    ("retention_payable", "Retention payable (subcontractors)"),
    ("vat_output", "VAT output payable"),
    ("wht_payable", "Withholding tax payable"),
    ("paye_payable", "PAYE payable"),
    ("nssf_payable", "NSSF payable"),
    ("shif_payable", "SHIF payable"),
    ("housing_payable", "Housing levy payable"),
    ("nita_payable", "NITA payable"),
    ("net_pay_payable", "Net salaries payable"),
    ("other_deductions_payable", "Other payroll deductions payable"),
    ("revenue", "Contract revenue"),
    ("materials_expense", "Materials cost"),
    ("safety_expense", "Health and safety cost"),
    ("labour_expense", "Labour cost"),
    ("subcontract_expense", "Subcontractor cost"),
    ("stock_adjustment", "Stock adjustments and losses"),
    ("opening_equity", "Opening balance equity"),
]


class Account(AuditedModel):
    TYPES = [
        ("asset", "Asset"),
        ("liability", "Liability"),
        ("equity", "Equity"),
        ("income", "Income"),
        ("expense", "Expense"),
    ]

    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=150)
    account_type = models.CharField(max_length=10, choices=TYPES)
    role = models.CharField(
        max_length=30, choices=ROLES, null=True, blank=True, unique=True,
        help_text="Lets the automatic postings find this account.",
    )
    is_bank = models.BooleanField("Reconcile against bank statements", default=False)
    allow_manual = models.BooleanField("Manual journals may use this account", default=True)
    is_active = models.BooleanField(default=True)
    description = models.CharField(max_length=250, blank=True)

    class Meta:
        ordering = ["code"]

    def save(self, *args, **kwargs):
        self.role = self.role or None
        super().save(*args, **kwargs)

    @classmethod
    def for_role(cls, role):
        try:
            return cls.objects.get(role=role, is_active=True)
        except cls.DoesNotExist:
            raise AccountingError(f"No account is set up for the role '{role}'.")

    def balance(self, as_at=None):
        lines = self.lines.filter(entry__status="approved")
        if as_at:
            lines = lines.filter(entry__entry_date__lte=as_at)
        total = lines.aggregate(d=Sum("debit"), c=Sum("credit"))
        debit, credit = total["d"] or ZERO, total["c"] or ZERO
        return debit - credit if self.account_type in ("asset", "expense") else credit - debit

    def __str__(self):
        return f"{self.code} {self.name}"


class AccountingPeriod(AuditedModel):
    STATUS = [("open", "Open"), ("closed", "Closed")]

    start_date = models.DateField(unique=True)
    end_date = models.DateField()
    status = models.CharField(max_length=6, choices=STATUS, default="open", editable=False)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    closed_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-start_date"]
        permissions = [
            ("close_accountingperiod", "Can close accounting periods"),
            ("reopen_accountingperiod", "Can reopen accounting periods"),
        ]

    @classmethod
    def for_date(cls, day):
        start = day.replace(day=1)
        end = day.replace(day=calendar.monthrange(day.year, day.month)[1])
        period, _ = cls.objects.get_or_create(start_date=start, defaults={"end_date": end})
        return period

    def close(self, user):
        if self.status == "closed":
            raise AccountingError("This period is already closed.")
        if AccountingPeriod.objects.filter(
            start_date__lt=self.start_date, status="open"
        ).exists():
            raise AccountingError("Close the earlier periods first.")
        if JournalEntry.objects.filter(period=self, status__in=("draft", "submitted")).exists():
            raise AccountingError("There are manual journals still waiting in this period.")
        self.status = "closed"
        self.closed_by = user
        self.closed_at = timezone.now()
        self.updated_by = user
        self.save()

    def reopen(self, user):
        if self.status != "closed":
            raise AccountingError("This period is not closed.")
        if AccountingPeriod.objects.filter(start_date__gt=self.start_date, status="closed").exists():
            raise AccountingError("Reopen the later periods first.")
        self.status = "open"
        self.closed_by = None
        self.closed_at = None
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.start_date:%B %Y} ({self.get_status_display()})"


def effective_date(day):
    """The date a posting really lands on: the same day if its month is open."""
    if AccountingPeriod.for_date(day).status == "open":
        return day
    today = timezone.localdate()
    if AccountingPeriod.for_date(today).status == "open":
        return today
    raise AccountingError("The period is closed, and so is the current one.")


class JournalEntry(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Posted"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "accounting.approve_journalentry"

    entry_number = models.CharField(max_length=30, unique=True, editable=False)
    entry_date = models.DateField(default=timezone.localdate)
    period = models.ForeignKey(
        AccountingPeriod, on_delete=models.PROTECT, related_name="entries", editable=False
    )
    description = models.CharField(max_length=250)
    source_type = models.CharField(max_length=30, default="manual", editable=False)
    source_key = models.CharField(max_length=60, null=True, blank=True, unique=True, editable=False)
    reverses = models.OneToOneField(
        "self", null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="reversed_by",
    )
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-entry_date", "-id"]
        verbose_name_plural = "Journal entries"
        permissions = [
            ("approve_journalentry", "Can approve and reject manual journals"),
            ("reverse_journalentry", "Can reverse posted entries"),
            ("post_to_ledger", "Can post pending transactions to the ledger"),
        ]

    @property
    def is_editable(self):
        return self.source_type == "manual" and self.status in ("draft", "rejected")

    @property
    def total_debit(self):
        return sum((l.debit for l in self.lines.all()), ZERO)

    @property
    def total_credit(self):
        return sum((l.credit for l in self.lines.all()), ZERO)

    def clean(self):
        if self.source_type == "manual" and self.status in ("draft", "rejected") and self.entry_date:
            if AccountingPeriod.for_date(self.entry_date).status != "open":
                raise ValidationError({"entry_date": "That accounting period is closed."})

    def save(self, *args, **kwargs):
        if not self.entry_number:
            self.entry_number = next_document_number("JNL")
        self.period = AccountingPeriod.for_date(self.entry_date)
        super().save(*args, **kwargs)

    def _check(self):
        problems = []
        lines = list(self.lines.select_related("account"))
        if len(lines) < 2:
            problems.append("A journal needs at least two lines.")
        debit = sum((l.debit for l in lines), ZERO)
        credit = sum((l.credit for l in lines), ZERO)
        if debit != credit:
            problems.append(f"Debits ({debit:,.2f}) and credits ({credit:,.2f}) must be equal.")
        for line in lines:
            if not line.account.allow_manual:
                problems.append(f"Account {line.account.code} cannot be used in manual journals.")
        if AccountingPeriod.for_date(self.entry_date).status != "open":
            problems.append("The accounting period is closed.")
        if problems:
            raise ApprovalError(" ".join(problems))

    def submit(self, user):
        self._check()
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            self._check()
            super().approve(user, comment)

    def reverse(self, user):
        if self.status != "approved":
            raise AccountingError("Only a posted entry can be reversed.")
        if JournalEntry.objects.filter(reverses=self).exists():
            raise AccountingError("This entry has already been reversed.")
        if self.source_type == "reversal":
            raise AccountingError("A reversal cannot itself be reversed.")
        today = timezone.localdate()
        if AccountingPeriod.for_date(today).status != "open":
            raise AccountingError("The current accounting period is closed.")
        with transaction.atomic():
            entry = JournalEntry.objects.create(
                entry_date=today, description=f"Reversal of {self.entry_number}",
                source_type="reversal", source_key=f"reversal:{self.pk}",
                reverses=self, status="approved", created_by=user, updated_by=user,
            )
            JournalLine.objects.bulk_create([
                JournalLine(
                    entry=entry, account=l.account, project=l.project,
                    description=f"Reversal: {l.description}"[:250],
                    debit=l.credit, credit=l.debit,
                )
                for l in self.lines.all()
            ])
        return entry

    def __str__(self):
        return f"{self.entry_number} - {self.description[:50]}"


RECONCILE_FIELDS = {"reconciled_on", "reconciled_by"}


class JournalLine(models.Model):
    entry = models.ForeignKey(JournalEntry, on_delete=models.CASCADE, related_name="lines")
    account = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="lines")
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    description = models.CharField(max_length=250, blank=True)
    debit = models.DecimalField(max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    credit = models.DecimalField(max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)])
    reconciled_on = models.DateField(null=True, blank=True, editable=False)
    reconciled_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["id"]

    def clean(self):
        if (self.debit > 0) == (self.credit > 0):
            raise ValidationError("Enter either a debit or a credit amount, not both or neither.")

    def save(self, *args, **kwargs):
        editable = self.entry.is_editable
        if self._state.adding:
            if not editable:
                raise ValidationError("Lines cannot be added to a posted entry.")
        elif not editable:
            fields = set(kwargs.get("update_fields") or [])
            if not fields or not fields <= RECONCILE_FIELDS:
                raise ValidationError("Posted journal lines cannot be changed.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        if not self.entry.is_editable:
            raise ValidationError("Posted journal lines cannot be deleted.")
        super().delete(*args, **kwargs)

    def __str__(self):
        return f"{self.account.code} Dr {self.debit} Cr {self.credit}"


class SupplierInvoice(ApprovableModel):
    TYPES = [
        ("po", "Against a purchase order"),
        ("expense", "Direct expense (no order)"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "accounting.approve_supplierinvoice"

    invoice_number = models.CharField(max_length=30, unique=True, editable=False)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="invoices")
    invoice_type = models.CharField(max_length=8, choices=TYPES, default="po")
    purchase_order = models.ForeignKey(
        PurchaseOrder, null=True, blank=True, on_delete=models.PROTECT,
        related_name="supplier_invoices",
    )
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        help_text="For direct expenses charged to a project.",
    )
    expense_account = models.ForeignKey(
        Account, null=True, blank=True, on_delete=models.PROTECT, related_name="+",
        limit_choices_to={"account_type": "expense"},
    )
    cost_category = models.CharField(
        max_length=12, choices=MANUAL_CATEGORIES, blank=True,
        help_text="For direct expenses charged to a project: where it shows in the cost report.",
    )
    supplier_invoice_number = models.CharField("Supplier's invoice number", max_length=60)
    invoice_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)
    description = models.CharField(max_length=250, blank=True)
    net_amount = models.DecimalField(
        "Amount excluding VAT", max_digits=15, decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    vat_amount = models.DecimalField(
        max_digits=15, decimal_places=2, default=0, validators=[MinValueValidator(0)]
    )
    override_reason = models.CharField(
        max_length=250, blank=True,
        help_text="Needed if the invoice is more than the goods received and not yet invoiced.",
    )
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    cost_entry = models.ForeignKey(
        "costcontrol.CostEntry", null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["-invoice_date", "-id"]
        unique_together = ("supplier", "supplier_invoice_number")
        permissions = [("approve_supplierinvoice", "Can approve supplier invoices")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def total(self):
        return self.net_amount + self.vat_amount

    @property
    def paid_total(self):
        total = self.payments.aggregate(t=Sum("amount"))["t"]
        return total or ZERO

    @property
    def balance(self):
        return self.total - self.paid_total if self.status == "approved" else ZERO

    @property
    def payment_status(self):
        if self.status != "approved":
            return "-"
        if self.balance <= 0:
            return "Paid"
        if self.due_date and self.due_date < timezone.localdate():
            return "Overdue"
        return "Part paid" if self.paid_total > 0 else "Unpaid"

    def po_received_value(self):
        if not self.purchase_order_id:
            return ZERO
        return sum(
            (money(l.received_quantity * l.unit_price) for l in self.purchase_order.lines.all()),
            ZERO,
        )

    def po_invoiced_before(self):
        others = SupplierInvoice.objects.filter(
            purchase_order=self.purchase_order, status="approved"
        ).exclude(pk=self.pk)
        return sum((i.net_amount for i in others), ZERO)

    def uninvoiced_received(self):
        return self.po_received_value() - self.po_invoiced_before()

    def clean(self):
        errors = {}
        if self.supplier_id:
            if self.vat_amount > 0 and not self.supplier.vat_registered:
                errors["vat_amount"] = "This supplier is not VAT-registered, so there is no VAT."
        if self.invoice_type == "po":
            if not self.purchase_order_id:
                errors["purchase_order"] = "Choose the purchase order."
            elif self.supplier_id and self.purchase_order.supplier_id != self.supplier_id:
                errors["purchase_order"] = "This order belongs to a different supplier."
        else:
            for name, label in (
                ("project", "project"), ("expense_account", "expense account"),
            ):
                if not getattr(self, f"{name}_id"):
                    errors[name] = f"Choose the {label}."
            if not self.cost_category:
                errors["cost_category"] = "Choose where it shows in the cost report."
        if self.invoice_date and self.invoice_date > timezone.localdate():
            errors["invoice_date"] = "The date cannot be in the future."
        if self.due_date and self.invoice_date and self.due_date < self.invoice_date:
            errors["due_date"] = "The due date cannot be before the invoice date."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.invoice_number:
            self.invoice_number = next_document_number("SIN")
        if not self.due_date and self.supplier_id:
            from datetime import timedelta

            self.due_date = self.invoice_date + timedelta(days=self.supplier.payment_terms_days)
        super().save(*args, **kwargs)

    def match_problems(self):
        problems = []
        if self.invoice_type == "po" and self.purchase_order_id:
            if self.purchase_order.status in ("draft", "submitted", "rejected", "cancelled"):
                problems.append("The purchase order is not active.")
            uninvoiced = self.uninvoiced_received()
            tolerance = max(Decimal("1.00"), money(abs(uninvoiced) * Decimal("0.01")))
            if self.net_amount > uninvoiced + tolerance and not self.override_reason.strip():
                problems.append(
                    f"The invoice ({self.net_amount:,.2f}) is more than the goods received "
                    f"and not yet invoiced ({uninvoiced:,.2f}). Receive the goods first, "
                    f"or give an override reason."
                )
        return problems

    def submit(self, user):
        problems = self.match_problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def approve(self, user, comment=""):
        with transaction.atomic():
            problems = self.match_problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            super().approve(user, comment)
            if self.invoice_type == "expense":
                entry = CostEntry.objects.create(
                    project=self.project, category=self.cost_category,
                    entry_date=min(self.invoice_date, timezone.localdate()),
                    description=f"{self.supplier.name}: {self.description or 'invoice'}"[:200],
                    reference=self.invoice_number, amount=self.net_amount,
                    created_by=user, updated_by=user,
                )
                self.cost_entry = entry
                self.save(update_fields=["cost_entry", "updated_at"])

    def __str__(self):
        return f"{self.invoice_number} ({self.supplier.name})"


class SupplierPayment(AuditedModel):
    METHODS = [
        ("bank", "Bank transfer"),
        ("cheque", "Cheque"),
        ("mobile", "Mobile money"),
        ("cash", "Cash"),
    ]

    invoice = models.ForeignKey(SupplierInvoice, on_delete=models.PROTECT, related_name="payments")
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(
        max_digits=15, decimal_places=2,
        help_text="Use a minus sign to correct an earlier payment.",
    )
    method = models.CharField(max_length=10, choices=METHODS, default="bank")
    reference = models.CharField(max_length=60, blank=True)
    notes = models.CharField(max_length=200, blank=True)

    class Meta:
        ordering = ["-payment_date", "-id"]

    def _bounds_problem(self, invoice):
        new_total = invoice.paid_total + self.amount
        if new_total > invoice.total:
            return f"This would pay more than is owed (balance {invoice.balance:,.2f})."
        if new_total < 0:
            return "This would take the total paid below zero."
        return None

    def clean(self):
        errors = {}
        if self.amount == 0:
            errors["amount"] = "The amount cannot be zero."
        if self.payment_date and self.payment_date > timezone.localdate():
            errors["payment_date"] = "The date cannot be in the future."
        if self.invoice_id:
            if self.invoice.status != "approved":
                errors["invoice"] = "Only an approved invoice can be paid."
            elif self._state.adding and self.amount != 0:
                problem = self._bounds_problem(self.invoice)
                if problem:
                    errors["amount"] = problem
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Payments cannot be changed. Record a correcting entry instead.")
        with transaction.atomic():
            invoice = SupplierInvoice.objects.select_for_update().get(pk=self.invoice_id)
            problem = self._bounds_problem(invoice)
            if problem:
                raise ValidationError(problem)
            super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Payments cannot be deleted.")

    def __str__(self):
        return f"{self.payment_date} {self.amount:,.2f}"


class CashbookEntry(AuditedModel):
    KINDS = [
        ("receipt", "Money received"),
        ("payment", "Money paid out"),
        ("transfer", "Transfer between company accounts"),
    ]

    entry_number = models.CharField(max_length=30, unique=True, editable=False)
    bank_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="+",
        verbose_name="Bank / cash account",
    )
    entry_date = models.DateField(default=timezone.localdate)
    kind = models.CharField(max_length=10, choices=KINDS)
    amount = models.DecimalField(
        max_digits=15, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    counter_account = models.ForeignKey(
        Account, on_delete=models.PROTECT, related_name="+",
        help_text="What the money was for, or the account it moved to.",
    )
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    party = models.CharField("Received from / paid to", max_length=150, blank=True)
    description = models.CharField(max_length=250)
    reference = models.CharField(max_length=60, blank=True)

    class Meta:
        ordering = ["-entry_date", "-id"]
        verbose_name_plural = "Cash book entries"

    def clean(self):
        errors = {}
        if self.entry_date and self.entry_date > timezone.localdate():
            errors["entry_date"] = "The date cannot be in the future."
        if self.counter_account_id and self.bank_account_id:
            if self.counter_account_id == self.bank_account_id:
                errors["counter_account"] = "The two accounts must be different."
            elif not self.counter_account.allow_manual:
                errors["counter_account"] = "This account cannot be used for manual entries."
            elif self.kind == "transfer" and not (
                self.counter_account.is_bank or self.counter_account.role == "cash"
            ):
                errors["counter_account"] = "A transfer must go to a bank or cash account."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("Cash book entries cannot be changed. Enter a correcting entry.")
        self.entry_number = next_document_number("CBK")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Cash book entries cannot be deleted.")

    def __str__(self):
        return f"{self.entry_number} {self.get_kind_display()} {self.amount:,.2f}"