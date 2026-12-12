from decimal import ROUND_HALF_UP, Decimal

from django.db.models import Sum

from contracts.models import ClientInvoice
from inventory.models import StockMovement
from planning.models import Activity
from procurement.models import PurchaseOrder

from .models import CATEGORIES, CostEntry, ProjectBudget

ZERO = Decimal("0")


def money(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def overall_progress(project):
    activities = list(Activity.objects.filter(project=project))
    if not activities:
        return None
    total_cost = sum((a.planned_cost for a in activities), ZERO)
    if total_cost > 0:
        return sum(a.percent_complete * a.planned_cost for a in activities) / total_cost
    return sum((a.percent_complete for a in activities), ZERO) / len(activities)


def cost_report(project):
    budget = ProjectBudget.objects.filter(project=project, status="approved").first()
    budget_by_cat = {key: ZERO for key, _ in CATEGORIES}
    if budget:
        for line in budget.lines.all():
            budget_by_cat[line.category] += line.amount

    # materials: issues to the project minus returns, from the stock ledger
    materials = {}
    safety_cost = ZERO
    moves = StockMovement.objects.filter(
        project=project, movement_type__in=("issue", "return")
    ).select_related("material__unit", "material__category")
    for m in moves:
        row = materials.setdefault(
            m.material_id, [m.material.name, m.material.unit.code, ZERO, ZERO]
        )
        row[2] -= m.quantity
        row[3] -= m.quantity * m.unit_cost
        if m.material.category.is_safety:
            safety_cost -= m.quantity * m.unit_cost
    material_cost = money(sum((r[3] for r in materials.values()), ZERO))
    safety_material = money(safety_cost)

    actual_by_cat = {key: ZERO for key, _ in CATEGORIES}
    actual_by_cat["material"] = material_cost - safety_material
    actual_by_cat["safety"] = safety_material
    for item in CostEntry.objects.filter(project=project).values("category").annotate(
        t=Sum("amount")
    ):
        actual_by_cat[item["category"]] += item["t"]
    rows = []
    for key, label in CATEGORIES:
        planned, actual = budget_by_cat[key], actual_by_cat[key]
        rows.append({
            "label": label,
            "budget": planned,
            "actual": actual,
            "variance": planned - actual,
            "pct": (actual / planned * 100).quantize(Decimal("0.1")) if planned > 0 else None,
            "over": actual > planned,
            "no_budget": planned == 0 and actual > 0,
        })

    budget_total = sum(budget_by_cat.values(), ZERO)
    actual_total = sum(actual_by_cat.values(), ZERO)

    # open commitments: approved orders linked to this project's requisitions
    commitments = ZERO
    orders = PurchaseOrder.objects.filter(
        requisition__project=project,
        status__in=["approved", "issued", "acknowledged", "partially_delivered"],
    ).prefetch_related("lines")
    for po in orders:
        for line in po.lines.all():
            commitments += (line.quantity - line.received_quantity) * line.unit_price

    # forecast
    progress = overall_progress(project)
    note = ""
    if budget_total == 0:
        forecast = actual_total
        note = "There is no approved budget for this project yet."
    elif progress is None:
        forecast = max(budget_total, actual_total)
        note = "The project has no activities, so progress is unknown. Showing the budget."
    elif progress < 10:
        forecast = max(budget_total, actual_total)
        note = "Progress is below 10%, so the forecast uses the budget."
    else:
        forecast = actual_total / (progress / 100)
    contract_record = getattr(project, "client_contract", None)
    if contract_record and contract_record.status == "approved":
        contract = contract_record.revised_sum
    else:
        contract = project.contract_sum

    invoices = list(ClientInvoice.objects.filter(contract__project=project))
    invoiced = sum((i.amount for i in invoices), ZERO)
    received = sum((i.receipts_total for i in invoices), ZERO)
    receivable = sum((i.balance for i in invoices), ZERO)

    return {
        "project": project,
        "budget": budget,
        "rows": rows,
        "totals": {
            "budget": budget_total, "actual": actual_total,
            "variance": budget_total - actual_total,
            "pct": (actual_total / budget_total * 100).quantize(Decimal("0.1"))
            if budget_total > 0 else None,
        },
        "materials": sorted(
            ([n, u, q, money(c)] for n, u, q, c in materials.values() if q or c),
            key=lambda r: r[3], reverse=True,
        ),
        "commitments": money(commitments),
        "progress": None if progress is None else progress.quantize(Decimal("0.1")),
        "forecast": money(forecast),
        "cost_to_complete": money(max(forecast - actual_total, ZERO)),
        "forecast_overrun": money(forecast - budget_total) if budget_total else None,
        "contract": contract,
        "planned_margin": contract - budget_total,
        "forecast_margin": contract - money(forecast),
        "note": note,
        "invoiced": invoiced,
        "received": received,
        "receivable": receivable,
    }