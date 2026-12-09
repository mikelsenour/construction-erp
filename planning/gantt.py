from datetime import date, timedelta
from decimal import ROUND_CEILING, Decimal

from django.utils import timezone

from .models import Activity, ProjectPhase

ONE_DAY = timedelta(days=1)


def analyse(activities, today):
    """Float, critical path and forecast dates for a list of activities."""
    by_id = {a.pk: a for a in activities}
    preds = {a.pk: [p.pk for p in a.predecessors.all() if p.pk in by_id] for a in activities}
    succs = {a.pk: [s.pk for s in a.successors.all() if s.pk in by_id] for a in activities}

    # order so that every activity comes after the ones it follows
    indegree = {pk: len(preds[pk]) for pk in by_id}
    ready = sorted((pk for pk, n in indegree.items() if n == 0),
                   key=lambda pk: by_id[pk].planned_start)
    order = []
    while ready:
        pk = ready.pop(0)
        order.append(pk)
        for nxt in succs[pk]:
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
    if len(order) != len(activities):  # should not happen: cycles are refused
        order = sorted(by_id, key=lambda pk: by_id[pk].planned_start)

    duration = {pk: by_id[pk].duration_days for pk in by_id}

    # forward pass: earliest dates
    es, ef = {}, {}
    for pk in order:
        start = by_id[pk].planned_start
        for p in preds[pk]:
            start = max(start, ef[p] + ONE_DAY)
        es[pk] = start
        ef[pk] = start + timedelta(days=duration[pk] - 1)
    project_end = max(ef.values())

    # backward pass: latest dates
    ls = {}
    for pk in reversed(order):
        if succs[pk]:
            late_finish = min(ls[s] for s in succs[pk]) - ONE_DAY
        else:
            late_finish = project_end
        ls[pk] = late_finish - timedelta(days=duration[pk] - 1)

    # forecast
    fs, ff = {}, {}
    for pk in order:
        a = by_id[pk]
        if a.actual_finish:
            fs[pk] = a.actual_start or a.planned_start
            ff[pk] = a.actual_finish
            continue
        pred_finish = max((ff[p] for p in preds[pk]), default=None)
        if a.actual_start:
            fs[pk] = a.actual_start
            pct = a.percent_complete
            if pct > 0:
                elapsed = max((today - a.actual_start).days + 1, 1)
                total_days = (Decimal(elapsed) * 100 / pct).to_integral_value(
                    rounding=ROUND_CEILING
                )
                finish = a.actual_start + timedelta(days=int(total_days) - 1)
            else:
                finish = a.planned_finish
            ff[pk] = max(finish, today)
        else:
            start = max(a.planned_start, today) if a.planned_start < today else a.planned_start
            if pred_finish:
                start = max(start, pred_finish + ONE_DAY)
            fs[pk] = start
            ff[pk] = start + timedelta(days=duration[pk] - 1)

    info = {}
    for pk, a in by_id.items():
        float_days = (ls[pk] - es[pk]).days
        if today < a.planned_start:
            expected = Decimal("0")
        elif today >= a.planned_finish:
            expected = Decimal("100")
        else:
            expected = (
                Decimal((today - a.planned_start).days + 1) * 100 / duration[pk]
            ).quantize(Decimal("0.1"))
        info[pk] = {
            "float": float_days,
            "critical": float_days == 0 and a.actual_finish is None,
            "forecast_start": fs[pk],
            "forecast_finish": ff[pk],
            "expected": expected,
        }
    return info


def build_gantt(project, phase_id=None, responsible_id=None, today=None):
    today = today or timezone.localdate()
    activities = list(
        Activity.objects.filter(project=project)
        .select_related("phase", "responsible")
        .prefetch_related("predecessors", "successors")
    )
    context = {"project": project, "today": today, "empty": not activities}
    if not activities:
        return context

    info = analyse(activities, today)
    visible = [
        a for a in activities
        if (not phase_id or a.phase_id == phase_id)
        and (not responsible_id or a.responsible_id == responsible_id)
    ]

    responsibles = {}
    for a in activities:
        if a.responsible_id:
            responsibles[a.responsible_id] = a.responsible.get_full_name() or a.responsible.username
    context.update(
        phases=ProjectPhase.objects.filter(project=project),
        responsibles=sorted(responsibles.items(), key=lambda kv: kv[1]),
        selected_phase=phase_id,
        selected_responsible=responsible_id,
    )

    # ---- summary (always for the whole project)
    baselines = [a.baseline_finish for a in activities if a.baseline_finish]
    planned_end = max(a.planned_finish for a in activities)
    forecast_end = max(i["forecast_finish"] for i in info.values())
    total_cost = sum((a.planned_cost for a in activities), Decimal("0"))
    if total_cost > 0:
        overall = sum(a.percent_complete * a.planned_cost for a in activities) / total_cost
    else:
        overall = sum((a.percent_complete for a in activities), Decimal("0")) / len(activities)
    context["summary"] = [
        ("Overall progress", f"{overall.quantize(Decimal('0.1'))}%"),
        ("Baseline completion", f"{max(baselines):%d %b %Y}" if baselines else "Not set"),
        ("Planned completion", f"{planned_end:%d %b %Y}"),
        ("Forecast completion", f"{forecast_end:%d %b %Y}"),
        ("Forecast delay against plan", f"{(forecast_end - planned_end).days} days"),
        (
            "Delay against baseline",
            f"{(forecast_end - max(baselines)).days} days" if baselines else "-",
        ),
        (
            "Delayed activities",
            str(sum(1 for a in activities if a.progress_status.startswith("Delayed"))),
        ),
        ("Critical activities", str(sum(1 for i in info.values() if i["critical"]))),
    ]

    if not visible:
        context["rows"] = []
        context["monitoring"] = []
        return context

    # ---- timeline geometry
    points = []
    for a in visible:
        points += [a.planned_start, a.planned_finish, info[a.pk]["forecast_finish"]]
        for d in (a.baseline_start, a.baseline_finish, a.actual_start):
            if d:
                points.append(d)
    min_date = min(points) - timedelta(days=2)
    max_date = max(points) + timedelta(days=2)
    total_days = (max_date - min_date).days + 1
    day_px = max(6, min(24, 1000 // total_days))

    def x(d):
        return (d - min_date).days * day_px

    months = []
    cursor = date(min_date.year, min_date.month, 1)
    while cursor <= max_date:
        nxt = date(cursor.year + (cursor.month == 12), cursor.month % 12 + 1, 1)
        first = max(cursor, min_date)
        last = min(nxt - ONE_DAY, max_date)
        months.append({
            "label": cursor.strftime("%b %Y"),
            "style": f"left:{x(first)}px;width:{((last - first).days + 1) * day_px}px",
        })
        cursor = nxt

    today_style = None
    if min_date <= today <= max_date:
        today_style = f"left:{x(today) + day_px // 2}px"

    rows, monitoring = [], []
    current_phase = None
    for a in sorted(visible, key=lambda a: (a.phase.sort_order, a.phase_id, a.sequence)):
        if a.phase_id != current_phase:
            current_phase = a.phase_id
            rows.append({"kind": "phase", "title": f"{a.phase.code}  {a.phase.name}"})
        i = info[a.pk]
        status = a.progress_status
        css = "done" if a.actual_finish else "delayed" if status.startswith("Delayed") else "ok"
        if i["critical"]:
            css += " critical"
        width = a.duration_days * day_px
        bars = []
        if a.is_milestone:
            bars.append({"cls": "milestone", "style": f"left:{x(a.planned_finish)}px"})
        else:
            bars.append({"cls": f"bar {css}", "style": f"left:{x(a.planned_start)}px;width:{width}px"})
            pct = float(a.percent_complete)
            if pct > 0:
                bars.append({
                    "cls": "progress",
                    "style": f"left:{x(a.planned_start)}px;width:{int(width * pct / 100)}px",
                })
        if a.baseline_start:
            bars.append({
                "cls": "baseline",
                "style": f"left:{x(a.baseline_start)}px;"
                         f"width:{((a.baseline_finish - a.baseline_start).days + 1) * day_px}px",
            })
        if i["forecast_finish"] > a.planned_finish and not a.actual_finish:
            bars.append({
                "cls": "forecast",
                "style": f"left:{x(a.planned_finish)}px;"
                         f"width:{(i['forecast_finish'] - a.planned_finish).days * day_px}px",
            })
        label = f"{a.code}  {a.name}"
        title = (
            f"{label}\nPlanned {a.planned_start:%d %b} to {a.planned_finish:%d %b %Y}"
            f"\nComplete {a.percent_complete}%  |  {status}"
            f"\nFloat {i['float']} days"
        )
        rows.append({
            "kind": "activity", "label": label, "title": title,
            "responsible": (a.responsible.get_full_name() or a.responsible.username)
            if a.responsible_id else "",
            "pct": a.percent_complete, "bars": bars, "critical": i["critical"],
        })
        monitoring.append({
            "code": a.code, "name": a.name,
            "responsible": (a.responsible.get_full_name() or a.responsible.username)
            if a.responsible_id else "",
            "planned_start": a.planned_start, "planned_finish": a.planned_finish,
            "baseline_finish": a.baseline_finish,
            "baseline_slip": (a.planned_finish - a.baseline_finish).days
            if a.baseline_finish else None,
            "forecast_finish": i["forecast_finish"],
            "forecast_slip": (i["forecast_finish"] - a.planned_finish).days,
            "expected": i["expected"], "actual": a.percent_complete,
            "variance": (a.percent_complete - i["expected"]).quantize(Decimal("0.1")),
            "status": status, "float": i["float"], "critical": i["critical"],
            "follows": ", ".join(p.code for p in a.predecessors.all()),
        })

    context.update(
        rows=rows, monitoring=monitoring, months=months,
        chart_width=total_days * day_px, today_style=today_style,
    )
    return context