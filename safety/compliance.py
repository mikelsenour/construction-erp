from datetime import timedelta

from django.utils import timezone

from .models import DailySafetyRecord

WORKING_DAYS = {0, 1, 2, 3, 4, 5}  # Monday to Saturday. Sundays are not expected.


def compliance(projects, days=14, today=None):
    today = today or timezone.localdate()
    rows = []
    for project in projects:
        start = today - timedelta(days=days - 1)
        if project.planned_start and project.planned_start > start:
            start = project.planned_start
        recorded = set(
            DailySafetyRecord.objects.filter(
                project=project, record_date__gte=start, record_date__lte=today
            ).values_list("record_date", flat=True)
        )
        missing = []
        day = start
        while day < today:  # today is not "missing" until the day is over
            if day.weekday() in WORKING_DAYS and day not in recorded:
                missing.append(day)
            day += timedelta(days=1)
        rows.append({"project": project, "today_done": today in recorded, "missing": missing})
    return {"rows": rows, "days": days, "today": today}