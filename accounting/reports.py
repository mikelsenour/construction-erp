from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q, Sum
from django.utils import timezone

from core.models import Company

from .models import Account, JournalLine, SupplierInvoice

ZERO = Decimal("0")


def fmt(value):
    return f"{value:,.2f}"


def row(*cells, bold=False):
    return {"cells": list(cells), "bold": bold}


def table(title, columns, rows, text_cols=1):
    return {"title": title, "columns": columns, "rows": rows, "text_cols": text_cols}


def _lines(start=None, end=None, project=None):
    qs = JournalLine.objects.filter(entry__status="approved")
    if start:
        qs = qs.filter(entry__entry_date__gte=start)
    if end:
        qs = qs.filter(entry__entry_date__lte=end)
    if project:
        qs = qs.filter(project=project)
    return qs


def _totals(qs):
    return {
        r["account"]: (r["d"] or ZERO, r["c"] or ZERO)
        for r in qs.values("account").annotate(d=Sum("debit"), c=Sum("credit"))
    }


def _net(totals, account, credit_normal):
    d, c = totals.get(account.pk, (ZERO, ZERO))
    return c - d if credit_normal else d - c


def fy_start(as_at):
    company = Company.objects.first()
    month = company.financial_year_start_month if company else 1
    year = as_at.year if as_at.month >= month else as_at.year - 1
    return date(year, month, 1)


def trial_balance(as_at):
    totals = _totals(_lines(end=as_at))
    rows, total_d, total_c = [], ZERO, ZERO
    for account in Account.objects.all():
        d, c = totals.get(account.pk, (ZERO, ZERO))
        net = d - c
        if net == 0:
            continue
        debit, credit = (net, ZERO) if net > 0 else (ZERO, -net)
        total_d += debit
        total_c += credit
        rows.append(row(str(account), fmt(debit) if debit else "", fmt(credit) if credit else ""))
    rows.append(row("TOTAL", fmt(total_d), fmt(total_c), bold=True))
    note = "The ledger is in balance." if total_d == total_c else (
        f"OUT OF BALANCE by {fmt(abs(total_d - total_c))}. Please investigate."
    )
    return {
        "title": f"Trial balance as at {as_at:%d %b %Y}", "note": note,
        "tables": [table("", ["Account", "Debit", "Credit"], rows)],
    }


def profit_and_loss(start, end, project=None):
    totals = _totals(_lines(start, end, project))
    income_rows, expense_rows = [], []
    income = expense = ZERO
    for account in Account.objects.filter(account_type="income"):
        amount = _net(totals, account, True)
        if amount:
            income += amount
            income_rows.append(row(str(account), fmt(amount)))
    for account in Account.objects.filter(account_type="expense"):
        amount = _net(totals, account, False)
        if amount:
            expense += amount
            expense_rows.append(row(str(account), fmt(amount)))
    income_rows.append(row("Total income", fmt(income), bold=True))
    expense_rows.append(row("Total expenses", fmt(expense), bold=True))
    profit = income - expense
    scope = f" for {project}" if project else ""
    return {
        "title": f"Profit and loss{scope}: {start:%d %b %Y} to {end:%d %b %Y}",
        "note": "Expenses without a project (such as overheads) appear only when no project is chosen." if not project else
                "Only lines tagged to this project are included.",
        "tables": [
            table("Income", ["Account", "Amount"], income_rows),
            table("Expenses", ["Account", "Amount"], expense_rows),
            table("Result", ["", "Amount"], [row("NET PROFIT / (LOSS)", fmt(profit), bold=True)]),
        ],
    }


def balance_sheet(as_at):
    start = fy_start(as_at)
    all_totals = _totals(_lines(end=as_at))
    prior_totals = _totals(_lines(end=start - timedelta(days=1)))

    def section(kind, credit_normal):
        rows, total = [], ZERO
        for account in Account.objects.filter(account_type=kind):
            amount = _net(all_totals, account, credit_normal)
            if amount:
                total += amount
                rows.append(row(str(account), fmt(amount)))
        return rows, total

    def profit(totals):
        income = sum((_net(totals, a, True) for a in Account.objects.filter(account_type="income")), ZERO)
        expense = sum((_net(totals, a, False) for a in Account.objects.filter(account_type="expense")), ZERO)
        return income - expense

    asset_rows, assets = section("asset", False)
    liability_rows, liabilities = section("liability", True)
    equity_rows, equity = section("equity", True)
    prior = profit(prior_totals)
    current = profit(all_totals) - prior
    equity_rows += [
        row("Accumulated profit from earlier years", fmt(prior)),
        row(f"Profit for the year to date (from {start:%d %b %Y})", fmt(current)),
    ]
    equity += prior + current
    asset_rows.append(row("TOTAL ASSETS", fmt(assets), bold=True))
    liability_rows.append(row("Total liabilities", fmt(liabilities), bold=True))
    equity_rows.append(row("Total equity", fmt(equity), bold=True))
    difference = assets - (liabilities + equity)
    note = "The balance sheet balances." if difference == 0 else f"DOES NOT BALANCE: difference {fmt(difference)}."
    return {
        "title": f"Balance sheet as at {as_at:%d %b %Y}", "note": note,
        "tables": [
            table("Assets", ["Account", "Amount"], asset_rows),
            table("Liabilities", ["Account", "Amount"], liability_rows),
            table("Equity", ["Account", "Amount"], equity_rows),
            table("Check", ["", "Amount"], [row("Liabilities plus equity", fmt(liabilities + equity), bold=True)]),
        ],
    }


CASH_LABELS = {
    "clientreceipt": "Received from clients",
    "supplierpayment": "Paid to suppliers",
    "subcontractpayment": "Paid to subcontractors",
    "payrollpaid": "Net salaries paid",
    "cashbook": "Cash book receipts and payments",
    "manual": "Manual journals",
    "reversal": "Reversals",
}


def cash_flow(start, end):
    cash_ids = list(
        Account.objects.filter(Q(is_bank=True) | Q(role__in=["cash", "bank", "mobile"]))
        .values_list("pk", flat=True)
    )
    base = JournalLine.objects.filter(entry__status="approved", account_id__in=cash_ids)
    before = base.filter(entry__entry_date__lt=start).aggregate(d=Sum("debit"), c=Sum("credit"))
    opening = (before["d"] or ZERO) - (before["c"] or ZERO)
    groups = (
        base.filter(entry__entry_date__gte=start, entry__entry_date__lte=end)
        .values("entry__source_type").annotate(d=Sum("debit"), c=Sum("credit"))
    )
    rows = [row("Opening cash and bank balances", fmt(opening), bold=True)]
    movement = ZERO
    for g in sorted(groups, key=lambda g: g["entry__source_type"]):
        net = (g["d"] or ZERO) - (g["c"] or ZERO)
        if net:
            movement += net
            label = CASH_LABELS.get(g["entry__source_type"], g["entry__source_type"])
            rows.append(row(label, fmt(net)))
    rows.append(row("Net movement", fmt(movement), bold=True))
    rows.append(row("Closing cash and bank balances", fmt(opening + movement), bold=True))
    return {
        "title": f"Cash flow: {start:%d %b %Y} to {end:%d %b %Y}",
        "note": "Cash receipts and payments grouped by where they came from. Transfers between your own accounts cancel out.",
        "tables": [table("", ["", "Amount"], rows)],
    }


def general_ledger(account, start, end):
    before = _lines(end=start - timedelta(days=1)).filter(account=account).aggregate(
        d=Sum("debit"), c=Sum("credit")
    )
    debit_normal = account.account_type in ("asset", "expense")
    opening = (before["d"] or ZERO) - (before["c"] or ZERO)
    if not debit_normal:
        opening = -opening
    rows = [row("", "Opening balance", "", "", "", fmt(opening), bold=True)]
    running = opening
    lines = _lines(start, end).filter(account=account).select_related("entry", "project").order_by(
        "entry__entry_date", "id"
    )
    for line in lines:
        running += (line.debit - line.credit) if debit_normal else (line.credit - line.debit)
        rows.append(row(
            f"{line.entry.entry_date:%d %b %Y}", line.entry.entry_number,
            f"{line.entry.description[:60]} {line.description}".strip(),
            fmt(line.debit) if line.debit else "", fmt(line.credit) if line.credit else "",
            fmt(running),
        ))
    rows.append(row("", "Closing balance", "", "", "", fmt(running), bold=True))
    return {
        "title": f"General ledger: {account}, {start:%d %b %Y} to {end:%d %b %Y}",
        "tables": [table("", ["Date", "Entry", "Description", "Debit", "Credit", "Balance"], rows, 3)],
    }


BUCKET_LABELS = ["Not yet due", "1-30 days", "31-60 days", "61-90 days", "Over 90 days"]


def _bucket_index(days):
    for index, limit in enumerate((0, 30, 60, 90)):
        if days <= limit:
            return index
    return 4


def ap_ageing(today=None):
    from subcontractors.models import SubcontractApplication

    today = today or timezone.localdate()
    parties = {}

    def add(name, due, balance):
        cells = parties.setdefault(name, [ZERO] * 5)
        cells[_bucket_index((today - due).days)] += balance

    for invoice in SupplierInvoice.objects.filter(status="approved").select_related("supplier"):
        if invoice.balance > 0:
            add(invoice.supplier.name, invoice.due_date, invoice.balance)
    for app in SubcontractApplication.objects.filter(status="approved").select_related(
        "subcontract__subcontractor"
    ):
        if app.balance > 0:
            due = app.period_end + timedelta(days=app.subcontract.payment_terms_days)
            add(f"{app.subcontract.subcontractor.name} (subcontractor)", due, app.balance)
    rows, totals = [], [ZERO] * 5
    for name in sorted(parties):
        cells = parties[name]
        totals = [t + c for t, c in zip(totals, cells)]
        rows.append(row(name, *[fmt(c) for c in cells], fmt(sum(cells, ZERO))))
    if rows:
        rows.append(row("TOTAL", *[fmt(t) for t in totals], fmt(sum(totals, ZERO)), bold=True))
    return {
        "title": f"Amounts we owe, by how long they have been due (as at {today:%d %b %Y})",
        "tables": [table("", ["Supplier / subcontractor"] + BUCKET_LABELS + ["Total"], rows)],
    }


def control_check():
    from contracts.models import ClientInvoice
    from inventory.models import StockBalance
    from subcontractors.models import SubcontractApplication

    def ledger(role):
        account = Account.objects.filter(role=role).first()
        return account.balance() if account else ZERO

    checks = [
        ("Accounts receivable vs client invoice balances", ledger("receivable"),
         sum((i.balance for i in ClientInvoice.objects.all()), ZERO)),
        ("Accounts payable (suppliers) vs supplier invoice balances", ledger("payable_supplier"),
         sum((i.balance for i in SupplierInvoice.objects.filter(status="approved")), ZERO)),
        ("Accounts payable (subcontractors) vs certificate balances", ledger("payable_subcontract"),
         sum((a.balance for a in SubcontractApplication.objects.filter(status="approved")), ZERO)),
        ("Inventory vs stock valuation", ledger("inventory"),
         sum((b.value for b in StockBalance.objects.all()), ZERO)),
    ]
    rows = [
        row(label, fmt(gl), fmt(sub), fmt(gl - sub), bold=(gl != sub))
        for label, gl, sub in checks
    ]
    return {
        "title": "Control accounts against the records behind them",
        "note": "Post pending transactions first. Differences of a few cents on inventory come from rounding.",
        "tables": [table("", ["Check", "Ledger", "Records", "Difference"], rows)],
    }


def bank_reconciliation(account, as_at, statement_balance=None):
    lines = JournalLine.objects.filter(
        account=account, entry__status="approved", entry__entry_date__lte=as_at
    ).select_related("entry")
    agg = lines.aggregate(d=Sum("debit"), c=Sum("credit"))
    ledger = (agg["d"] or ZERO) - (agg["c"] or ZERO)
    rec = lines.exclude(reconciled_on__isnull=True).aggregate(d=Sum("debit"), c=Sum("credit"))
    reconciled = (rec["d"] or ZERO) - (rec["c"] or ZERO)
    open_lines = lines.filter(reconciled_on__isnull=True).order_by("entry__entry_date", "id")
    receipts = [l for l in open_lines if l.debit > 0]
    payments = [l for l in open_lines if l.credit > 0]
    summary = [
        row("Ledger balance", fmt(ledger)),
        row("Reconciled balance (items that have cleared the bank)", fmt(reconciled), bold=True),
        row("Receipts not yet on the bank statement", fmt(sum((l.debit for l in receipts), ZERO))),
        row("Payments not yet on the bank statement", fmt(sum((l.credit for l in payments), ZERO))),
    ]
    note = "Mark each line that appears on the bank statement as reconciled (Journal lines list). The reconciled balance should then equal the statement balance."
    if statement_balance is not None:
        difference = statement_balance - reconciled
        summary.append(row("Statement balance you entered", fmt(statement_balance)))
        summary.append(row("DIFFERENCE (statement less reconciled)", fmt(difference), bold=True))
        note = "Reconciled." if difference == 0 else "There is a difference to explain."

    def listing(items, field):
        return [
            row(f"{l.entry.entry_date:%d %b %Y}", l.entry.entry_number,
                f"{l.entry.description[:70]} {l.description}".strip(), fmt(getattr(l, field)))
            for l in items
        ]

    return {
        "title": f"Bank reconciliation: {account} as at {as_at:%d %b %Y}", "note": note,
        "tables": [
            table("Summary", ["", "Amount"], summary),
            table("Receipts not yet cleared", ["Date", "Entry", "Description", "Amount"], listing(receipts, "debit"), 3),
            table("Payments not yet cleared", ["Date", "Entry", "Description", "Amount"], listing(payments, "credit"), 3),
        ],
    }