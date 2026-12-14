from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models, transaction
from django.db.models import Q
from django.utils import timezone

from core.models import ApprovableModel, ApprovalError, AuditedModel, Company
from core.numbering import next_document_number
from costcontrol.models import CostEntry
from projects.models import Project

LEVELS = [
    ("foreman", "Foreman"),
    ("supervisor", "Supervisor / engineer"),
    ("tradesman", "Tradesman (skilled)"),
    ("operator", "Plant operator / driver"),
    ("helper", "Helper / labourer"),
    ("other", "Other"),
]
PERCENT = dict(
    max_digits=5, decimal_places=2,
    validators=[MinValueValidator(0), MaxValueValidator(100)],
)
PAID_STATUSES = ("present", "paid_leave", "sick")


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


class PayrollError(Exception):
    pass


# ------------------------------------------------------------ statutory rates
class StatutoryRuleSet(AuditedModel):
    name = models.CharField(max_length=150)
    effective_from = models.DateField(unique=True)
    personal_relief = models.DecimalField(
        "Monthly personal relief", max_digits=12, decimal_places=2,
        default=0, validators=[MinValueValidator(0)],
    )
    nssf_lower_limit = models.DecimalField(max_digits=12, decimal_places=2)
    nssf_upper_limit = models.DecimalField(max_digits=12, decimal_places=2)
    nssf_employee_rate = models.DecimalField(default=6, **PERCENT)
    nssf_employer_rate = models.DecimalField(default=6, **PERCENT)
    shif_rate = models.DecimalField("SHIF rate (employee)", default=Decimal("2.75"), **PERCENT)
    shif_minimum = models.DecimalField(max_digits=12, decimal_places=2, default=300)
    housing_employee_rate = models.DecimalField(default=Decimal("1.5"), **PERCENT)
    housing_employer_rate = models.DecimalField(default=Decimal("1.5"), **PERCENT)
    nita_amount = models.DecimalField(
        "NITA levy per employee per month (employer)", max_digits=12, decimal_places=2, default=50
    )
    deduct_nssf_before_paye = models.BooleanField(default=True)
    deduct_shif_before_paye = models.BooleanField(default=True)
    deduct_housing_before_paye = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    verified = models.BooleanField(default=False, editable=False)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    verified_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-effective_from"]
        verbose_name = "Statutory rate set"
        permissions = [("verify_ruleset", "Can verify statutory rate sets")]

    def clean(self):
        if (
            self.nssf_lower_limit is not None and self.nssf_upper_limit is not None
            and self.nssf_lower_limit > self.nssf_upper_limit
        ):
            raise ValidationError({"nssf_upper_limit": "The upper limit cannot be below the lower limit."})

    @classmethod
    def for_date(cls, day):
        return cls.objects.filter(effective_from__lte=day).order_by("-effective_from").first()

    def verify(self, user):
        if self.verified:
            raise PayrollError("This rate set is already verified.")
        if not self.bands.exists():
            raise PayrollError("Add the PAYE bands first.")
        self.verified = True
        self.verified_by = user
        self.verified_at = timezone.now()
        self.updated_by = user
        self.save()

    # ---- calculations
    def paye(self, taxable):
        bands = list(self.bands.order_by("lower_bound"))
        tax = Decimal("0")
        for i, band in enumerate(bands):
            upper = bands[i + 1].lower_bound if i + 1 < len(bands) else None
            if taxable <= band.lower_bound:
                break
            top = taxable if upper is None else min(taxable, upper)
            tax += (top - band.lower_bound) * band.rate / 100
        return money(tax)

    def nssf(self, gross):
        # both tiers use the same percentage, so the total is rate x pay up to the upper limit
        base = min(gross, self.nssf_upper_limit)
        return (
            money(base * self.nssf_employee_rate / 100),
            money(base * self.nssf_employer_rate / 100),
        )

    def shif(self, gross):
        if gross <= 0:
            return Decimal("0")
        return max(money(gross * self.shif_rate / 100), self.shif_minimum)

    def housing(self, gross):
        return (
            money(gross * self.housing_employee_rate / 100),
            money(gross * self.housing_employer_rate / 100),
        )

    def __str__(self):
        return f"{self.name} (from {self.effective_from})"


class PayeBand(AuditedModel):
    rule_set = models.ForeignKey(StatutoryRuleSet, on_delete=models.CASCADE, related_name="bands")
    lower_bound = models.DecimalField(
        "Monthly income above", max_digits=12, decimal_places=2,
        help_text="The band runs from here to the next band's start.",
    )
    rate = models.DecimalField("Tax rate %", **PERCENT)

    class Meta:
        ordering = ["lower_bound"]
        unique_together = ("rule_set", "lower_bound")

    def __str__(self):
        return f"From {self.lower_bound:,.2f}: {self.rate}%"


# ------------------------------------------------------------------ employees
class Employee(AuditedModel):
    EMPLOYMENT = [
        ("permanent", "Permanent"),
        ("contract", "Fixed-term contract"),
        ("casual", "Casual / daily"),
    ]
    PAY_BASIS = [
        ("monthly", "Monthly salary"),
        ("daily", "Daily rate"),
        ("hourly", "Hourly rate"),
    ]
    STATUS = [("active", "Active"), ("on_leave", "On leave"), ("terminated", "Terminated")]

    employee_number = models.CharField(max_length=30, unique=True, editable=False)
    full_name = models.CharField(max_length=150)
    id_number = models.CharField("ID / passport number", max_length=30, blank=True)
    kra_pin = models.CharField("KRA PIN", max_length=20, blank=True)
    nssf_number = models.CharField(max_length=30, blank=True)
    sha_number = models.CharField("SHA / SHIF number", max_length=30, blank=True)
    phone = models.CharField(max_length=30, blank=True)
    email = models.EmailField(blank=True)
    address = models.TextField(blank=True)
    emergency_contact_name = models.CharField(max_length=150, blank=True)
    emergency_contact_phone = models.CharField(max_length=30, blank=True)
    job_title = models.CharField(max_length=100)
    department = models.CharField(max_length=100, blank=True)
    level = models.CharField(max_length=12, choices=LEVELS, default="helper")
    employment_type = models.CharField(max_length=10, choices=EMPLOYMENT, default="permanent")
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="active")
    reporting_manager = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="+",
    )
    current_project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="employees",
        help_text="Where this person normally works. Attendance registers start from this.",
    )
    pay_basis = models.CharField(max_length=8, choices=PAY_BASIS, default="monthly")
    basic_rate = models.DecimalField(
        "Basic pay rate", max_digits=12, decimal_places=2, default=0,
        validators=[MinValueValidator(0)],
        help_text="The monthly salary, the daily rate or the hourly rate, depending on the pay basis.",
    )
    overtime_multiplier = models.DecimalField(
        max_digits=3, decimal_places=1, default=Decimal("1.5"),
        validators=[MinValueValidator(1)],
    )

    class Meta:
        ordering = ["full_name"]

    def clean(self):
        errors = {}
        if self.end_date and self.start_date and self.end_date < self.start_date:
            errors["end_date"] = "The end date cannot be before the start date."
        if self.status == "terminated" and not self.end_date:
            errors["end_date"] = "Enter the date employment ended."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.employee_number:
            self.employee_number = next_document_number("EMP")
        super().save(*args, **kwargs)

    def document_issues(self):
        today = timezone.localdate()
        return [
            f"{d.get_doc_type_display()} expired on {d.expiry_date:%d %b %Y}"
            for d in self.documents.all()
            if d.expiry_date and d.expiry_date < today
        ]

    def __str__(self):
        return f"{self.employee_number} {self.full_name}"


class EmployeeBankAccount(AuditedModel):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="bank_accounts")
    bank_name = models.CharField(max_length=150)
    branch = models.CharField(max_length=150, blank=True)
    account_name = models.CharField(max_length=200)
    account_number = models.CharField(max_length=50)
    mobile_money_number = models.CharField(max_length=30, blank=True)

    class Meta:
        verbose_name = "Employee bank / payment detail"
        verbose_name_plural = "Employee bank / payment details"

    def __str__(self):
        return f"{self.employee.full_name} - {self.bank_name}"


class RecurringItem(AuditedModel):
    name = models.CharField(max_length=100)
    monthly_amount = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    start_date = models.DateField(default=timezone.localdate)
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        abstract = True

    def active_between(self, start, end):
        return self.start_date <= end and (self.end_date is None or self.end_date >= start)

    def __str__(self):
        return f"{self.name} ({self.monthly_amount:,.2f})"


class EmployeeAllowance(RecurringItem):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="allowances")
    taxable = models.BooleanField(default=True)


class EmployeeDeduction(RecurringItem):
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="deductions")


class EmployeeDocument(AuditedModel):
    TYPES = [
        ("contract", "Employment contract"),
        ("id", "ID copy"),
        ("certificate", "Qualification or certificate"),
        ("licence", "Professional licence"),
        ("training", "Training record"),
        ("other", "Other"),
    ]
    employee = models.ForeignKey(Employee, on_delete=models.CASCADE, related_name="documents")
    doc_type = models.CharField("Type", max_length=12, choices=TYPES)
    title = models.CharField(max_length=150, blank=True)
    file = models.FileField(upload_to="employee_docs/")
    expiry_date = models.DateField(null=True, blank=True)

    def __str__(self):
        return self.title or self.get_doc_type_display()


class LeaveRecord(ApprovableModel):
    TYPES = [
        ("annual", "Annual leave"),
        ("sick", "Sick leave"),
        ("parental", "Maternity / paternity"),
        ("compassionate", "Compassionate leave"),
        ("unpaid", "Unpaid leave"),
        ("other", "Other"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "hr.approve_leaverecord"

    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="leave")
    leave_type = models.CharField(max_length=14, choices=TYPES, default="annual")
    start_date = models.DateField()
    end_date = models.DateField()
    reason = models.CharField(max_length=250, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-start_date"]
        permissions = [("approve_leaverecord", "Can approve and reject leave")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    @property
    def days(self):
        return (self.end_date - self.start_date).days + 1

    def clean(self):
        errors = {}
        if self.start_date and self.end_date:
            if self.end_date < self.start_date:
                errors["end_date"] = "The end date cannot be before the start date."
            elif self.employee_id:
                clash = LeaveRecord.objects.filter(
                    employee=self.employee, status__in=("submitted", "approved"),
                    start_date__lte=self.end_date, end_date__gte=self.start_date,
                ).exclude(pk=self.pk)
                if clash.exists():
                    errors["start_date"] = "This overlaps other leave for the employee."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.employee.full_name}: {self.get_leave_type_display()} {self.start_date}"


# ----------------------------------------------------------------- attendance
class DailyAttendance(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "hr.approve_dailyattendance"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="attendance_registers")
    date = models.DateField(default=timezone.localdate)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-date"]
        unique_together = ("project", "date")
        verbose_name = "Daily attendance register"
        permissions = [("approve_dailyattendance", "Can approve attendance registers")]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.date and self.date > timezone.localdate():
            errors["date"] = "The date cannot be in the future."
        if self._state.adding and self.project_id and self.project.status != "active":
            errors["project"] = "Registers can only be kept for active projects."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        adding = self._state.adding
        super().save(*args, **kwargs)
        if adding:
            company = Company.objects.first()
            hours = Decimal(company.standard_hours_per_day if company else 8)
            staff = Employee.objects.filter(
                current_project=self.project, start_date__lte=self.date
            ).filter(Q(end_date__isnull=True) | Q(end_date__gte=self.date)).exclude(
                status="terminated"
            )
            for employee in staff:
                if AttendanceLine.objects.filter(employee=employee, date=self.date).exists():
                    continue
                AttendanceLine.objects.create(
                    register=self, employee=employee, status="present", hours_worked=hours,
                    created_by=self.created_by, updated_by=self.updated_by,
                )

    def submit(self, user):
        if not self.lines.exists():
            raise ApprovalError("The register has no lines.")
        super().submit(user)

    def __str__(self):
        return f"{self.project.project_number} {self.date}"


class AttendanceLine(AuditedModel):
    STATUS = [
        ("present", "Present"),
        ("paid_leave", "Paid leave"),
        ("sick", "Sick (paid)"),
        ("unpaid_leave", "Unpaid leave"),
        ("absent", "Absent"),
        ("off", "Rest day / not scheduled"),
    ]

    register = models.ForeignKey(DailyAttendance, on_delete=models.CASCADE, related_name="lines")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="attendance")
    date = models.DateField(editable=False)
    status = models.CharField(max_length=12, choices=STATUS, default="present")
    hours_worked = models.DecimalField(
        max_digits=4, decimal_places=1, default=8,
        validators=[MinValueValidator(0), MaxValueValidator(24)],
    )
    overtime_hours = models.DecimalField(
        max_digits=4, decimal_places=1, default=0,
        validators=[MinValueValidator(0), MaxValueValidator(12)],
    )
    notes = models.CharField(max_length=150, blank=True)

    class Meta:
        unique_together = ("employee", "date")
        ordering = ["employee__full_name"]

    def clean(self):
        if self.register_id and self.employee_id:
            if AttendanceLine.objects.filter(
                employee=self.employee, date=self.register.date
            ).exclude(pk=self.pk).exists():
                raise ValidationError(
                    {"employee": "This employee is already on another register for this date."}
                )
            if self.employee.start_date > self.register.date:
                raise ValidationError({"employee": "The employee had not started on this date."})

    def save(self, *args, **kwargs):
        self.date = self.register.date
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.employee.full_name} {self.date}: {self.get_status_display()}"


# -------------------------------------------------------------------- payroll
class PayrollRun(ApprovableModel):
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "hr.approve_payrollrun"

    run_number = models.CharField(max_length=30, unique=True, editable=False)
    period_start = models.DateField(unique=True)
    period_end = models.DateField()
    title = models.CharField(max_length=150, blank=True)
    rule_set = models.ForeignKey(
        StatutoryRuleSet, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    unallocated_cost = models.DecimalField(
        "Cost not charged to a project", max_digits=15, decimal_places=2, default=0, editable=False
    )
    payment_reference = models.CharField(max_length=80, blank=True)
    paid_on = models.DateField(null=True, blank=True, editable=False)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )

    class Meta:
        ordering = ["-period_start"]
        permissions = [
            ("approve_payrollrun", "Can approve and reject payroll runs"),
            ("record_payroll_payment", "Can record payroll payments"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def clean(self):
        errors = {}
        if self.period_start and self.period_end:
            last_day = (
                self.period_start.replace(day=28) + timedelta(days=4)
            ).replace(day=1) - timedelta(days=1)
            if self.period_start.day != 1 or self.period_end != last_day:
                errors["period_end"] = "A payroll run covers one whole calendar month."
            elif self.period_end > timezone.localdate():
                errors["period_end"] = "The month has not ended yet."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.run_number:
            self.run_number = next_document_number("PAY")
        super().save(*args, **kwargs)

    # ---- generating the payslips
    def generate(self, user):
        if not self.is_editable:
            raise PayrollError("Payslips can only be generated for a draft or rejected run.")
        rule = StatutoryRuleSet.for_date(self.period_end)
        if rule is None:
            raise PayrollError("No statutory rate set covers this month.")
        if not rule.verified:
            raise PayrollError(
                f"The rate set '{rule.name}' has not been verified. Verify it first."
            )
        company = Company.objects.first()
        std_hours = Decimal(company.standard_hours_per_day if company else 8)
        work_days = Decimal(company.working_days_per_month if company else 26)
        warnings = []
        with transaction.atomic():
            run = PayrollRun.objects.select_for_update().get(pk=self.pk)
            run.payslips.all().delete()
            employees = Employee.objects.filter(start_date__lte=run.period_end).filter(
                Q(end_date__isnull=True) | Q(end_date__gte=run.period_start)
            )
            for employee in employees:
                run._build_payslip(employee, rule, std_hours, work_days, user, warnings)
            run.rule_set = rule
            run.updated_by = user
            run.save()
        return warnings

    def _build_payslip(self, emp, rule, std_hours, work_days, user, warnings):
        start, end = self.period_start, self.period_end
        days_in_period = (end - start).days + 1
        lines = list(AttendanceLine.objects.filter(
            employee=emp, date__range=(start, end), register__status="approved"
        ))
        paid_days = Decimal(sum(1 for l in lines if l.status in PAID_STATUSES))
        paid_hours = sum(
            (l.hours_worked if l.status == "present" else std_hours
             for l in lines if l.status in PAID_STATUSES), Decimal("0"),
        )
        overtime_hours = sum((l.overtime_hours for l in lines if l.status == "present"), Decimal("0"))

        if emp.pay_basis == "monthly":
            emp_start = max(emp.start_date, start)
            emp_end = min(emp.end_date or end, end)
            days_employed = Decimal((emp_end - emp_start).days + 1)
            basic = money(emp.basic_rate * days_employed / Decimal(days_in_period))
            hourly = emp.basic_rate / work_days / std_hours
        elif emp.pay_basis == "daily":
            basic = money(emp.basic_rate * paid_days)
            hourly = emp.basic_rate / std_hours
        else:
            basic = money(emp.basic_rate * paid_hours)
            hourly = emp.basic_rate
        overtime_pay = money(overtime_hours * hourly * emp.overtime_multiplier)

        taxable_allow = nontaxable_allow = Decimal("0")
        for allowance in emp.allowances.all():
            if allowance.active_between(start, end):
                if allowance.taxable:
                    taxable_allow += allowance.monthly_amount
                else:
                    nontaxable_allow += allowance.monthly_amount
        other_deductions = sum(
            (d.monthly_amount for d in emp.deductions.all() if d.active_between(start, end)),
            Decimal("0"),
        )
        earn_taxable = earn_nontaxable = Decimal("0")
        for adj in self.adjustments.filter(employee=emp):
            if adj.kind == "earning":
                if adj.taxable:
                    earn_taxable += adj.amount
                else:
                    earn_nontaxable += adj.amount
            else:
                other_deductions += adj.amount

        gross = basic + overtime_pay + taxable_allow + nontaxable_allow + earn_taxable + earn_nontaxable
        if gross <= 0:
            warnings.append(f"{emp.full_name}: nothing to pay this month (no approved attendance?).")
            return
        notes = []
        if emp.pay_basis != "monthly" and paid_days == 0:
            notes.append("No approved attendance")

        nssf_emp, nssf_er = rule.nssf(gross)
        shif = rule.shif(gross)
        housing_emp, housing_er = rule.housing(gross)
        taxable = gross - nontaxable_allow - earn_nontaxable
        if rule.deduct_nssf_before_paye:
            taxable -= nssf_emp
        if rule.deduct_shif_before_paye:
            taxable -= shif
        if rule.deduct_housing_before_paye:
            taxable -= housing_emp
        taxable = max(taxable, Decimal("0"))
        tax_before = rule.paye(taxable)
        relief = min(rule.personal_relief, tax_before)
        paye = tax_before - relief
        net = gross - nssf_emp - shif - housing_emp - paye - other_deductions
        if net < 0:
            warnings.append(f"{emp.full_name}: deductions are more than pay (net {net:,.2f}).")
            notes.append("Negative net pay")
        nita = rule.nita_amount
        Payslip.objects.create(
            run=self, employee=emp, days_paid=paid_days, hours_paid=paid_hours,
            overtime_hours=overtime_hours, basic_pay=basic, overtime_pay=overtime_pay,
            allowances_taxable=taxable_allow + earn_taxable,
            allowances_nontaxable=nontaxable_allow + earn_nontaxable,
            gross_pay=gross, nssf_employee=nssf_emp, shif=shif, housing_employee=housing_emp,
            taxable_pay=taxable, paye_before_relief=tax_before, personal_relief=relief,
            paye=paye, other_deductions=other_deductions, net_pay=net,
            nssf_employer=nssf_er, housing_employer=housing_er, nita=nita,
            employer_cost=gross + nssf_er + housing_er + nita,
            notes="; ".join(notes), created_by=user, updated_by=user,
        )

    # ---- totals and checks
    def total(self, field):
        return sum((getattr(s, field) for s in self.payslips.all()), Decimal("0"))

    def problems(self):
        problems = []
        if not self.payslips.exists():
            problems.append("Generate the payslips first.")
        if self.payslips.filter(net_pay__lt=0).exists():
            problems.append("Some payslips have negative net pay.")
        if self.rule_set_id and not self.rule_set.verified:
            problems.append("The statutory rate set is not verified.")
        return problems

    def submit(self, user):
        problems = self.problems()
        if problems:
            raise ApprovalError(" ".join(problems))
        super().submit(user)

    def _project_weights(self, emp, std_hours):
        weights = {}
        lines = AttendanceLine.objects.filter(
            employee=emp, date__range=(self.period_start, self.period_end),
            register__status="approved", status__in=PAID_STATUSES,
        ).select_related("register")
        for line in lines:
            hours = line.hours_worked if line.status == "present" else std_hours
            weights[line.register.project_id] = weights.get(line.register.project_id, Decimal("0")) + hours
        if not weights and emp.current_project_id:
            weights = {emp.current_project_id: Decimal("1")}
        return weights

    def approve(self, user, comment=""):
        with transaction.atomic():
            problems = self.problems()
            if problems:
                raise ApprovalError(" ".join(problems))
            super().approve(user, comment)
            company = Company.objects.first()
            std_hours = Decimal(company.standard_hours_per_day if company else 8)
            by_project, unallocated = {}, Decimal("0")
            for slip in self.payslips.select_related("employee"):
                weights = self._project_weights(slip.employee, std_hours)
                total_weight = sum(weights.values(), Decimal("0"))
                if total_weight <= 0:
                    unallocated += slip.employer_cost
                    continue
                remaining = slip.employer_cost
                items = list(weights.items())
                for index, (project_id, weight) in enumerate(items):
                    share = (
                        remaining if index == len(items) - 1
                        else money(slip.employer_cost * weight / total_weight)
                    )
                    remaining -= share
                    by_project[project_id] = by_project.get(project_id, Decimal("0")) + share
            for project_id, amount in by_project.items():
                if amount != 0:
                    CostEntry.objects.create(
                        project_id=project_id, category="labour",
                        entry_date=min(self.period_end, timezone.localdate()),
                        description=f"Payroll {self.run_number}: labour cost",
                        reference=self.run_number, amount=money(amount),
                        created_by=user, updated_by=user,
                    )
            self.unallocated_cost = unallocated
            self.save(update_fields=["unallocated_cost", "updated_at"])

    def mark_paid(self, user):
        if self.status != "approved":
            raise PayrollError("Only an approved run can be marked as paid.")
        if self.paid_on:
            raise PayrollError("This run is already marked as paid.")
        if not self.payment_reference.strip():
            raise PayrollError("Enter the payment reference and save first.")
        self.paid_on = timezone.localdate()
        self.paid_by = user
        self.updated_by = user
        self.save()

    def __str__(self):
        return f"{self.run_number} ({self.period_start:%B %Y})"


class PayrollAdjustment(AuditedModel):
    KINDS = [("earning", "Extra earning (for example a bonus)"), ("deduction", "Deduction")]

    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="adjustments")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="+")
    description = models.CharField(max_length=150)
    kind = models.CharField(max_length=10, choices=KINDS)
    amount = models.DecimalField(
        max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))]
    )
    taxable = models.BooleanField(default=True, help_text="For earnings only.")

    def __str__(self):
        return f"{self.employee.full_name}: {self.description}"


class Payslip(AuditedModel):
    run = models.ForeignKey(PayrollRun, on_delete=models.CASCADE, related_name="payslips")
    employee = models.ForeignKey(Employee, on_delete=models.PROTECT, related_name="payslips")
    days_paid = models.DecimalField(max_digits=5, decimal_places=1, default=0, editable=False)
    hours_paid = models.DecimalField(max_digits=7, decimal_places=1, default=0, editable=False)
    overtime_hours = models.DecimalField(max_digits=6, decimal_places=1, default=0, editable=False)
    basic_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    overtime_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    allowances_taxable = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    allowances_nontaxable = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    gross_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    nssf_employee = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    shif = models.DecimalField("SHIF", max_digits=12, decimal_places=2, default=0, editable=False)
    housing_employee = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    taxable_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    paye_before_relief = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    personal_relief = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    paye = models.DecimalField("PAYE", max_digits=12, decimal_places=2, default=0, editable=False)
    other_deductions = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    net_pay = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    nssf_employer = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    housing_employer = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    nita = models.DecimalField("NITA", max_digits=12, decimal_places=2, default=0, editable=False)
    employer_cost = models.DecimalField(max_digits=12, decimal_places=2, default=0, editable=False)
    notes = models.CharField(max_length=200, blank=True, editable=False)

    class Meta:
        unique_together = ("run", "employee")
        ordering = ["employee__full_name"]

    def __str__(self):
        return f"{self.employee.full_name} - {self.run.run_number}"