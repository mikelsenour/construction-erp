from datetime import date

from django.contrib import admin
from django.contrib.admin.views.decorators import staff_member_required
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from accounting.models import Account
from accounting.reports import fy_start
from core.models import Company
from projects.access import projects_for_user

from . import catalogue  # noqa: F401  (this registers the reports)
from .exports import export_pdf, export_xlsx
from .framework import GROUPS, REGISTRY, Params

from django.shortcuts import get_object_or_404

from . import dashboard as dash

def _date(request, name, default):
    value = request.GET.get(name, "")
    try:
        return date.fromisoformat(value) if value else default
    except ValueError:
        return default


@staff_member_required
def index(request):
    groups = [
        (group, [d for d in REGISTRY.values() if d.group == group and request.user.has_perm(d.permission)])
        for group in GROUPS
    ]
    context = admin.site.each_context(request)
    context.update(groups=[g for g in groups if g[1]], title="Reports", company=Company.objects.first())
    return render(request, "reports/index.html", context)


@staff_member_required
def run(request, slug):
    definition = REGISTRY.get(slug)
    if definition is None:
        raise Http404
    if not request.user.has_perm(definition.permission):
        raise PermissionDenied
    today = timezone.localdate()
    start = _date(request, "from", fy_start(today))
    end = _date(request, "to", today)
    as_at = _date(request, "as_at", today)
    visible = projects_for_user(request.user)
    pid = request.GET.get("project", "")
    project = visible.filter(pk=pid).first() if pid.isdigit() else None
    aid = request.GET.get("account", "")
    account = Account.objects.filter(pk=aid).first() if aid.isdigit() else Account.objects.first()
    params = Params(user=request.user, start=start, end=end, as_at=as_at, project=project, account=account)
    data = definition.func(params)

    filters, parts = [], []
    for name in definition.params:
        if name == "from":
            filters.append({"name": "from", "label": "From", "type": "date", "value": start.isoformat()})
            parts.append(f"From {start:%d %b %Y}")
        elif name == "to":
            filters.append({"name": "to", "label": "To", "type": "date", "value": end.isoformat()})
            parts.append(f"to {end:%d %b %Y}")
        elif name == "as_at":
            filters.append({"name": "as_at", "label": "As at", "type": "date", "value": as_at.isoformat()})
            parts.append(f"As at {as_at:%d %b %Y}")
        elif name == "project":
            choices = [("", "All my projects")] + [(p.pk, str(p)) for p in visible]
            filters.append({"name": "project", "label": "Project", "type": "select",
                            "value": project.pk if project else "", "choices": choices})
            parts.append(f"Project: {project}" if project else "All projects")
        elif name == "account":
            choices = [(a.pk, str(a)) for a in Account.objects.all()]
            filters.append({"name": "account", "label": "Account", "type": "select",
                            "value": account.pk if account else "", "choices": choices})
    filters_text = "; ".join(parts)
    company = Company.objects.first()

    fmt = request.GET.get("format")
    filename = f"{slug}-{today:%Y%m%d}"
    if fmt == "xlsx":
        response = HttpResponse(
            export_xlsx(data, filters_text, company),
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
        return response
    if fmt == "pdf":
        response = HttpResponse(export_pdf(data, filters_text, company), content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
        return response

    query = request.GET.copy()
    query.pop("format", None)
    context = admin.site.each_context(request)
    context.update(data, definition=definition, filters=filters, filters_text=filters_text,
                   company=company, generated=timezone.localtime(), query=query.urlencode())
    return render(request, "reports/report.html", context)

@staff_member_required
def portfolio(request):
    if not request.user.has_perm("projects.view_project"):
        raise PermissionDenied
    context = admin.site.each_context(request)
    context.update(title="Project dashboards",
                   rows=dash.portfolio(projects_for_user(request.user), request.user))
    return render(request, "reports/portfolio.html", context)


@staff_member_required
def project_dashboard(request, project_id):
    if not request.user.has_perm("projects.view_project"):
        raise PermissionDenied
    project = get_object_or_404(projects_for_user(request.user), pk=project_id)
    context = admin.site.each_context(request)
    context.update(dash.build(project, request.user), title=f"Dashboard: {project}")
    return render(request, "reports/dashboard.html", context)