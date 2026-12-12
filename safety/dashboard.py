from datetime import timedelta
from decimal import Decimal

from django.db.models import Count
from django.utils import timezone

from catalogue.models import Material
from costcontrol.reports import cost_report
from inventory.models import StockBalance

from .compliance import compliance
from .models import (
    LEVELS, DailySafetyRecord, Incident, SiteWorker, TreatmentLine, WorkerAbsence,
)

ZERO = Decimal("0")


def stock_status(store=None):
    materials = list(
        Material.objects.filter(category__is_safety=True, is_active=True)
        .select_related("category", "unit").order_by("category__name", "name")
    )
    balances = StockBalance.objects.filter(material__in=materials)
    if store:
        balances = balances.filter(store=store)
    totals = {}
    for balance in balances:
        totals[balance.material_id] = totals.get(balance.material_id, ZERO) + balance.quantity
    rows = []
    for m in materials:
        qty = totals.get(m.pk, ZERO)
        if qty <= 0:
            status, rank = "Not in stock", 0
        elif m.reorder_level > 0 and qty <= m.reorder_level:
            status, rank = "Low", 1
        else:
            status, rank = "OK", 2
        rows.append({
            "code": m.material_code, "name": m.name, "category": m.category.name,
            "unit": m.unit.code, "quantity": qty, "reorder": m.reorder_level,
            "minimum": m.minimum_stock_level, "status": status, "rank": rank,
        })
    rows.sort(key=lambda r: (r["rank"], r["name"]))
    return rows


def project_dashboard(project, today=None):
    today = today or timezone.localdate()
    month_start = today.replace(day=1)
    level_labels = dict(LEVELS)

    # ---- today and the last 14 days
    record = DailySafetyRecord.objects.filter(project=project, record_date=today).first()
    today_levels = []
    if record:
        today_levels = [
            (line.get_level_display(), line.count) for line in record.headcount_lines.all()
        ]
    recent = {
        r.record_date: r
        for r in DailySafetyRecord.objects.filter(
            project=project, record_date__gte=today - timedelta(days=13)
        ).prefetch_related("headcount_lines", "treatments")
    }
    days = []
    for i in range(14):
        day = today - timedelta(days=i)
        r = recent.get(day)
        days.append({
            "date": day, "recorded": r is not None,
            "headcount": r.total_headcount if r else None,
            "treated": r.people_treated if r else None,
            "talk": r.toolbox_talk_held if r else None,
        })
    treated_month = TreatmentLine.objects.filter(
        record__project=project, record__record_date__gte=month_start
    ).count()
    recorded_days_month = DailySafetyRecord.objects.filter(
        project=project, record_date__gte=month_start
    ).count()

    # ---- personnel on the register
    registered = [
        (level_labels.get(row["level"], row["level"]), row["n"])
        for row in SiteWorker.objects.filter(project=project, status="active")
        .values("level").annotate(n=Count("id")).order_by("level")
    ]

    # ---- incidents
    incidents = list(Incident.objects.filter(project=project).select_related("worker"))
    counts = []
    for key, label in Incident.CATEGORIES:
        total = sum(1 for i in incidents if i.category == key)
        this_month = sum(
            1 for i in incidents if i.category == key and i.incident_date >= month_start
        )
        counts.append((label, total, this_month))
    serious = []
    for i in incidents:
        if i.category in Incident.SERIOUS:
            serious.append({
                "number": i.incident_number, "date": i.incident_date,
                "person": i.injured_name, "level": i.get_worker_level_display() or "-",
                "referred": "Yes" if i.referred else "No",
                "facility": i.facility_name or "-",
                "outcome": i.get_outcome_display() if i.outcome else "-",
                "authority": "Yes" if i.reported_to_authority else "No",
                "payer": i.get_treatment_paid_by_display(),
                "company_cost": i.company_cost, "lost_days": i.lost_days,
                "status": i.get_status_display(),
            })
    payers = []
    for key, label in Incident.PAYERS:
        matching = [i for i in incidents if i.treatment_paid_by == key and i.category in Incident.INJURY]
        if matching:
            payers.append((label, len(matching), sum((i.treatment_cost for i in matching), ZERO)))
    compensation_total = sum((i.company_compensation for i in incidents), ZERO)

    # ---- days off
    absences = list(WorkerAbsence.objects.filter(worker__project=project).select_related("worker"))
    off_now = [
        {"worker": a.worker.full_name, "level": a.worker.get_level_display(),
         "type": a.get_absence_type_display(), "since": a.start_date, "days": a.days_off}
        for a in absences if a.is_open
    ]
    by_type = {}
    for a in absences:
        start = max(a.start_date, month_start)
        end = min(a.end_date or today, today)
        if end >= start:
            label = a.get_absence_type_display()
            by_type[label] = by_type.get(label, 0) + (end - start).days + 1
    lost_days_total = sum(a.days_off for a in absences if a.absence_type == "work_injury")

    # ---- budget and stock
    report = cost_report(project)
    budget_row = next((r for r in report["rows"] if r["label"] == "Health and safety"), None)
    stock_rows = stock_status()
    alerts = [r for r in stock_rows if r["status"] != "OK"]

    return {
        "project": project, "today": today, "record": record,
        "today_levels": today_levels,
        "today_total": record.total_headcount if record else 0,
        "treated_today": record.people_treated if record else 0,
        "days": days,
        "compliance": compliance([project])["rows"][0],
        "treated_month": treated_month,
        "recorded_days_month": recorded_days_month,
        "average_treated": (
            (Decimal(treated_month) / recorded_days_month).quantize(Decimal("0.1"))
            if recorded_days_month else None
        ),
        "registered": registered,
        "registered_total": sum(n for _, n in registered),
        "incident_counts": counts,
        "serious": serious,
        "payers": payers,
        "compensation_total": compensation_total,
        "off_now": off_now,
        "absence_month": sorted(by_type.items()),
        "lost_days_total": lost_days_total,
        "budget": budget_row,
        "stock_alerts": alerts,
        "stock_not_in": sum(1 for r in stock_rows if r["status"] == "Not in stock"),
        "stock_low": sum(1 for r in stock_rows if r["status"] == "Low"),
    }