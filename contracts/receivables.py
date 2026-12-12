from decimal import Decimal

from django.utils import timezone

BUCKETS = [
    ("current", "Not yet due"),
    ("d30", "1-30 days"),
    ("d60", "31-60 days"),
    ("d90", "61-90 days"),
    ("over", "Over 90 days"),
]


def _bucket(days_overdue):
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "d30"
    if days_overdue <= 60:
        return "d60"
    if days_overdue <= 90:
        return "d90"
    return "over"


def ageing(invoices, today=None):
    today = today or timezone.localdate()
    zero = Decimal("0")
    clients, details = {}, []
    for invoice in invoices.select_related("contract__project__client"):
        balance = invoice.balance
        if balance <= 0:
            continue
        client = invoice.client
        days = (today - invoice.due_date).days
        key = _bucket(days)
        row = clients.setdefault(
            client.pk,
            {"client": client, "buckets": {k: zero for k, _ in BUCKETS}, "total": zero},
        )
        row["buckets"][key] += balance
        row["total"] += balance
        if days > 0:
            details.append({
                "client": client.name, "invoice": invoice.invoice_number,
                "project": invoice.contract.project.project_number,
                "due_date": invoice.due_date, "days": days, "balance": balance,
            })
    rows = []
    totals = {k: zero for k, _ in BUCKETS}
    grand = zero
    for row in sorted(clients.values(), key=lambda r: r["client"].name):
        for k, _ in BUCKETS:
            totals[k] += row["buckets"][k]
        grand += row["total"]
        rows.append({
            "client": row["client"],
            "cells": [row["buckets"][k] for k, _ in BUCKETS],
            "total": row["total"],
        })
    return {
        "labels": [label for _, label in BUCKETS],
        "rows": rows,
        "totals": [totals[k] for k, _ in BUCKETS],
        "grand_total": grand,
        "details": sorted(details, key=lambda d: -d["days"]),
    }


def statement(client, invoices):
    zero = Decimal("0")
    entries = []
    for invoice in invoices:
        entries.append((invoice.invoice_date, 0,
                        f"Invoice {invoice.invoice_number}: {invoice.description}",
                        invoice.amount, zero))
        for receipt in invoice.receipts.all():
            entries.append((receipt.receipt_date, 1,
                            f"Receipt {receipt.receipt_number} "
                            f"({receipt.get_method_display()}) {receipt.reference}",
                            zero, receipt.amount))
        for credit in invoice.credit_notes.filter(status="approved"):
            entries.append((credit.credit_date, 1,
                            f"Credit note {credit.credit_number}: {credit.reason[:60]}",
                            zero, credit.amount))
    entries.sort(key=lambda e: (e[0], e[1]))
    rows, running = [], zero
    for date, _, text, debit, credit in entries:
        running += debit - credit
        rows.append({"date": date, "text": text, "debit": debit,
                     "credit": credit, "balance": running})
    return {"client": client, "rows": rows, "closing": running}