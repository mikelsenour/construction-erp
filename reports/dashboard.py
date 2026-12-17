from datetime import timedelta
from decimal import Decimal

from django.utils import timezone

from contracts.models import ClientInvoice
from costcontrol.reports import cost_report, overall_progress
from documents.models import DocumentRevision
from inventory.models import StockBalance
from planning.gantt import analyse
from planning.models import Activity
from procurement.models import PurchaseOrder
from quality.models import InspectionRequest, MaterialTest, NonConformance
from requisitions.models import RequisitionLine
from safety.compliance import compliance
from safety.models import Incident, TreatmentLine
from sitework.models import SiteDiary

ZERO = Decimal("0")


def _q(value):
    return None if value is None else value.quantize(Decimal("0.1"))


def expected_progress(acts, info):
    if not acts:
        return None
    total = sum((a.planned_cost for a in acts), ZERO)
    if total > 0:
        return sum((info[a.pk]["expected"] * a.planned_cost for a in acts), ZERO) / total
    return sum((info[a.pk]["expected"] for a in acts), ZERO) / len(acts)


def build(project, user):
    today = timezone.localdate()
    has = user.has_perm
    acts = list(
        Activity.objects.filter(project=project)
        .prefetch_related("predecessors", "successors").select_related("responsible")
    )
    info = analyse(acts, today) if acts else {}
    actual = overall_progress(project)
    expected = expected_progress(acts, info)
    late = sorted(
        (a for a in acts if a.progress_status.startswith("Delayed")), key=lambda a: a.planned_finish
    )
    soon = today + timedelta(days=30)
    data = {
        "project": project, "today": today,
        "progress": {
            "actual": _q(actual), "expected": _q(expected),
            "variance": _q(actual - expected) if actual is not None and expected is not None else None,
        },
        "forecast_finish": max((i["forecast_finish"] for i in info.values()), default=None),
        "critical_count": sum(1 for i in info.values() if i["critical"]),
        "late": [
            {"code": a.code, "name": a.name, "who": a.responsible or "-", "due": a.planned_finish}
            for a in late[:8]
        ],
        "late_count": len(late),
        "milestones": [
            {"code": a.code, "name": a.name, "date": a.planned_finish}
            for a in sorted(
                (a for a in acts if a.is_milestone and not a.actual_finish
                 and today <= a.planned_finish <= soon),
                key=lambda a: a.planned_finish,
            )
        ],
        "finance": None, "supply": None, "quality": None, "safety": None,
        "diaries": None, "documents": None,
    }

    if has("costcontrol.view_projectbudget"):
        cr = cost_report(project)
        invoices = list(ClientInvoice.objects.filter(contract__project=project))
        overdue = [i for i in invoices if i.days_overdue > 0]
        data["finance"] = {
            "cr": cr, "overdue_count": len(overdue),
            "overdue_total": sum((i.balance for i in overdue), ZERO),
        }

    if has("requisitions.view_requisition"):
        lines = list(RequisitionLine.objects.filter(
            requisition__project=project,
            requisition__status__in=("approved", "partially_fulfilled"),
        ).select_related("material__unit", "requisition"))
        stock = {}
        for b in StockBalance.objects.filter(material_id__in={l.material_id for l in lines}):
            stock[b.material_id] = stock.get(b.material_id, ZERO) + b.quantity
        shortages = []
        for l in lines:
            remaining = l.quantity - l.fulfilled_quantity
            on_hand = stock.get(l.material_id, ZERO)
            if remaining > 0 and on_hand < remaining:
                shortages.append({
                    "material": l.material.name, "unit": l.material.unit.code,
                    "needed": remaining, "in_stock": on_hand, "on_order": l.ordered_quantity,
                })
        orders = PurchaseOrder.objects.filter(
            requisition__project=project,
            status__in=("approved", "issued", "acknowledged", "partially_delivered"),
        ).select_related("supplier")
        data["supply"] = {
            "shortages": shortages,
            "orders": [
                {"number": o.po_number, "supplier": o.supplier.name, "delivery": o.delivery_date,
                 "status": o.get_status_display(), "total": o.total}
                for o in orders[:8]
            ],
            "order_count": orders.count(),
        }

    if has("quality.view_nonconformance"):
        open_ncrs = NonConformance.objects.filter(project=project).exclude(status="closed")
        tests = MaterialTest.objects.filter(project=project)
        data["quality"] = {
            "open_ncrs": open_ncrs.count(),
            "overdue_ncrs": sum(1 for n in open_ncrs if n.is_overdue),
            "failed_tests": sum(1 for t in tests if t.outcome in ("Failed", "Overdue (result missing)")),
            "pending_inspections": InspectionRequest.objects.filter(project=project, status="pending").count(),
        }

    if has("safety.view_incident"):
        open_incidents = list(Incident.objects.filter(project=project).exclude(status="closed"))
        missing = compliance([project])["rows"][0]["missing"]
        data["safety"] = {
            "open": open_incidents,
            "lost_days": sum(i.lost_days for i in Incident.objects.filter(project=project)),
            "treated_week": TreatmentLine.objects.filter(
                record__project=project, record__record_date__gte=today - timedelta(days=6)
            ).count(),
            "missing_records": len(missing),
        }

    if has("sitework.view_sitediary"):
        data["diaries"] = list(
            SiteDiary.objects.filter(project=project).order_by("-diary_date")[:5]
        )
    if has("documents.view_documentrevision"):
        data["documents"] = list(
            DocumentRevision.objects.filter(document__project=project, status="approved")
            .select_related("document").order_by("-issue_date")[:5]
        )
    return data


def portfolio(projects, user):
    rows = []
    can_cost = user.has_perm("costcontrol.view_projectbudget")
    for project in projects.exclude(status="cancelled"):
        acts = list(Activity.objects.filter(project=project)
                    .prefetch_related("predecessors", "successors"))
        info = analyse(acts, timezone.localdate()) if acts else {}
        actual, expected = overall_progress(project), expected_progress(acts, info)
        row = {
            "project": project, "actual": _q(actual), "expected": _q(expected),
            "late": sum(1 for a in acts if a.progress_status.startswith("Delayed")),
            "ncrs": NonConformance.objects.filter(project=project).exclude(status="closed").count(),
            "incidents": Incident.objects.filter(project=project).exclude(status="closed").count(),
            "margin": None, "overdue": None,
        }
        if can_cost:
            cr = cost_report(project)
            row["margin"] = cr["forecast_margin"]
            row["overdue"] = sum(
                (i.balance for i in ClientInvoice.objects.filter(contract__project=project)
                 if i.days_overdue > 0), ZERO,
            )
        rows.append(row)
    return rows