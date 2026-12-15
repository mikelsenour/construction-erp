from decimal import Decimal

from django.db import transaction

from .models import (
    ZERO, Account, AccountingError, JournalEntry, JournalLine, effective_date, money,
)

METHOD_ROLE = {"bank": "bank", "cheque": "bank", "mobile": "mobile", "cash": "cash"}


def L(account, debit=ZERO, credit=ZERO, project=None, desc=""):
    return {"account": account, "debit": debit, "credit": credit, "project": project, "desc": desc}


def A(role):
    return Account.for_role(role)


def _method_account(method):
    return A(METHOD_ROLE.get(method, "bank"))


def post_entry(*, key, date, description, source_type, lines, user):
    """Create one posted journal entry for a source document, exactly once."""
    if JournalEntry.objects.filter(source_key=key).exists():
        return None
    clean = []
    for line in lines:
        net = (line["debit"] or ZERO) - (line["credit"] or ZERO)
        if net == 0:
            continue
        clean.append({
            **line,
            "debit": net if net > 0 else ZERO,
            "credit": -net if net < 0 else ZERO,
        })
    debit = sum((l["debit"] for l in clean), ZERO)
    credit = sum((l["credit"] for l in clean), ZERO)
    if debit != credit:
        raise AccountingError(f"debits {debit:,.2f} and credits {credit:,.2f} are not equal.")
    day = effective_date(date)
    note = "" if day == date else f" (dated {date:%d %b %Y}, posted late)"
    with transaction.atomic():
        entry = JournalEntry.objects.create(
            entry_date=day, description=(description + note)[:250], source_type=source_type,
            source_key=key, status="approved", created_by=user, updated_by=user,
        )
        JournalLine.objects.bulk_create([
            JournalLine(
                entry=entry, account=l["account"], project=l["project"],
                description=l["desc"][:250], debit=l["debit"], credit=l["credit"],
            )
            for l in clean
        ])
    return entry


# ----------------------------------------------------------------- posters
def _client_invoice(inv, user):
    project = inv.contract.project
    ar, retention = A("receivable"), A("retention_receivable")
    wht, revenue, vat = A("wht_receivable"), A("revenue"), A("vat_output")
    if inv.invoice_type == "certificate":
        f = {k: Decimal(v) for k, v in inv.figures.items()}
        lines = [
            L(ar, debit=inv.amount),
            L(retention, debit=f["retention_this_period"]),
            L(wht, debit=inv.withholding_tax_amount),
            L(revenue, credit=inv.net_amount, project=project),
            L(vat, credit=inv.vat_amount),
            L(retention, credit=f["retention_release"]),
        ]
    else:
        lines = [
            L(ar, debit=inv.amount),
            L(revenue, credit=inv.net_amount, project=project),
            L(vat, credit=inv.vat_amount),
        ]
    return dict(date=inv.invoice_date, lines=lines,
                description=f"Invoice {inv.invoice_number}: {inv.description}")


def _client_receipt(r, user):
    return dict(
        date=r.receipt_date,
        description=f"Receipt {r.receipt_number} for {r.invoice.invoice_number}",
        lines=[L(_method_account(r.method), debit=r.amount), L(A("receivable"), credit=r.amount)],
    )


def _credit_note(cn, user):
    invoice = cn.invoice
    rate = invoice.contract.vat_percent
    vat = money(cn.amount * rate / (100 + rate)) if rate else ZERO
    return dict(
        date=cn.credit_date,
        description=f"Credit note {cn.credit_number} on {invoice.invoice_number}",
        lines=[
            L(A("revenue"), debit=cn.amount - vat, project=invoice.contract.project),
            L(A("vat_output"), debit=vat),
            L(A("receivable"), credit=cn.amount),
        ],
    )


def _stock_movement(m, user):
    value = money(abs(m.quantity) * m.unit_cost)
    inventory = A("inventory")
    expense = A("safety_expense" if m.material.category.is_safety else "materials_expense")
    kind = m.movement_type
    if kind == "opening":
        lines = [L(inventory, debit=value), L(A("opening_equity"), credit=value)]
    elif kind == "receipt":
        lines = [L(inventory, debit=value), L(A("grni"), credit=value)]
    elif kind == "issue":
        lines = [L(expense, debit=value, project=m.project), L(inventory, credit=value)]
    elif kind == "return":
        lines = [L(inventory, debit=value), L(expense, credit=value, project=m.project)]
    elif kind == "adjustment_in":
        lines = [L(inventory, debit=value), L(A("stock_adjustment"), credit=value)]
    elif kind == "adjustment_out":
        lines = [L(A("stock_adjustment"), debit=value), L(inventory, credit=value)]
    elif kind == "transfer_out":
        lines = [L(A("inventory_transit"), debit=value), L(inventory, credit=value)]
    elif kind == "transfer_in":
        lines = [L(inventory, debit=value), L(A("inventory_transit"), credit=value)]
    else:
        raise AccountingError(f"unknown stock movement type '{kind}'.")
    return dict(
        date=m.movement_date, lines=lines,
        description=f"{m.get_movement_type_display()}: {m.material.name} {m.document_number}".strip(),
    )


def _supplier_invoice(inv, user):
    if inv.invoice_type == "po":
        cost = L(A("grni"), debit=inv.net_amount)
    else:
        cost = L(inv.expense_account, debit=inv.net_amount, project=inv.project)
    return dict(
        date=inv.invoice_date,
        description=f"Supplier invoice {inv.invoice_number} ({inv.supplier.name})",
        lines=[cost, L(A("vat_input"), debit=inv.vat_amount),
               L(A("payable_supplier"), credit=inv.total)],
    )


def _supplier_payment(p, user):
    return dict(
        date=p.payment_date,
        description=f"Payment for {p.invoice.invoice_number}",
        lines=[L(A("payable_supplier"), debit=p.amount), L(_method_account(p.method), credit=p.amount)],
    )


def _subcontract_application(app, user):
    contract = app.subcontract
    return dict(
        date=app.period_end,
        description=f"Subcontract certificate {app.application_number} ({contract.subcontractor.name})",
        lines=[
            L(A("subcontract_expense"), debit=app.cost_amount, project=contract.project),
            L(A("vat_input"), debit=app.vat_amount),
            L(A("retention_payable"), debit=app.retention_released),
            L(A("payable_subcontract"), credit=app.amount_payable),
            L(A("retention_payable"), credit=app.retention_this_period),
            L(A("wht_payable"), credit=app.withholding_tax_amount),
        ],
    )


def _subcontract_payment(p, user):
    return dict(
        date=p.payment_date,
        description=f"Subcontractor payment for {p.application.application_number}",
        lines=[L(A("payable_subcontract"), debit=p.amount), L(_method_account(p.method), credit=p.amount)],
    )


def _payroll(run, user):
    from costcontrol.models import CostEntry

    lines = [
        L(A("labour_expense"), debit=e.amount, project=e.project)
        for e in CostEntry.objects.filter(reference=run.run_number, category="labour")
    ]
    lines.append(L(A("labour_expense"), debit=run.unallocated_cost))
    t = run.total
    lines += [
        L(A("net_pay_payable"), credit=t("net_pay")),
        L(A("paye_payable"), credit=t("paye")),
        L(A("nssf_payable"), credit=t("nssf_employee") + t("nssf_employer")),
        L(A("shif_payable"), credit=t("shif")),
        L(A("housing_payable"), credit=t("housing_employee") + t("housing_employer")),
        L(A("nita_payable"), credit=t("nita")),
        L(A("other_deductions_payable"), credit=t("other_deductions")),
    ]
    return dict(date=run.period_end, lines=lines, description=f"Payroll {run.run_number}")


def _payroll_payment(run, user):
    return dict(
        date=run.paid_on,
        description=f"Net salaries paid for {run.run_number}",
        lines=[L(A("net_pay_payable"), debit=run.total("net_pay")), L(A("bank"), credit=run.total("net_pay"))],
    )


def _cashbook(e, user):
    bank = e.bank_account
    if e.kind == "receipt":
        lines = [L(bank, debit=e.amount), L(e.counter_account, credit=e.amount, project=e.project)]
    else:  # payment, or a transfer out of this account
        lines = [L(e.counter_account, debit=e.amount, project=e.project), L(bank, credit=e.amount)]
    return dict(date=e.entry_date, lines=lines,
                description=f"{e.entry_number}: {e.description}")


# ----------------------------------------------------------------- the sweep
def _sources():
    from contracts.models import ClientCreditNote, ClientInvoice, ClientReceipt
    from hr.models import PayrollRun
    from inventory.models import StockMovement
    from subcontractors.models import SubcontractApplication, SubcontractPayment

    from .models import CashbookEntry, SupplierInvoice, SupplierPayment

    return [
        ("Client invoices", "clientinvoice", ClientInvoice.objects.select_related("contract__project"), _client_invoice),
        ("Client receipts", "clientreceipt", ClientReceipt.objects.select_related("invoice"), _client_receipt),
        ("Client credit notes", "creditnote", ClientCreditNote.objects.filter(status="approved").select_related("invoice__contract__project"), _credit_note),
        ("Stock movements", "stockmovement", StockMovement.objects.select_related("material__category"), _stock_movement),
        ("Supplier invoices", "supplierinvoice", SupplierInvoice.objects.filter(status="approved").select_related("supplier", "expense_account"), _supplier_invoice),
        ("Supplier payments", "supplierpayment", SupplierPayment.objects.select_related("invoice"), _supplier_payment),
        ("Subcontract certificates", "subcontractapp", SubcontractApplication.objects.filter(status="approved").select_related("subcontract__subcontractor", "subcontract__project"), _subcontract_application),
        ("Subcontract payments", "subcontractpayment", SubcontractPayment.objects.select_related("application"), _subcontract_payment),
        ("Payroll runs", "payroll", PayrollRun.objects.filter(status="approved"), _payroll),
        ("Payroll payments", "payrollpaid", PayrollRun.objects.filter(status="approved", paid_on__isnull=False), _payroll_payment),
        ("Cash book entries", "cashbook", CashbookEntry.objects.select_related("bank_account", "counter_account"), _cashbook),
    ]


def pending():
    existing = set(
        JournalEntry.objects.exclude(source_key__isnull=True).values_list("source_key", flat=True)
    )
    result = []
    for label, prefix, queryset, poster in _sources():
        todo = [o for o in queryset if f"{prefix}:{o.pk}" not in existing]
        result.append((label, prefix, todo, poster))
    return result


def pending_counts():
    return [(label, len(todo)) for label, _, todo, _ in pending()]


def post_pending(user):
    posted, errors = 0, []
    for label, prefix, todo, poster in pending():
        for obj in todo:
            try:
                data = poster(obj, user)
                entry = post_entry(key=f"{prefix}:{obj.pk}", source_type=prefix, user=user, **data)
                if entry is None:  # nothing to post: leave a marker so it is not pending again
                    JournalEntry.objects.create(
                        entry_date=effective_date(data["date"]),
                        description=f"{data['description']} (no value)"[:250],
                        source_type=prefix, source_key=f"{prefix}:{obj.pk}",
                        status="approved", created_by=user, updated_by=user,
                    )
                posted += 1
            except AccountingError as exc:
                errors.append(f"{label}: {obj}: {exc}")
    return posted, errors