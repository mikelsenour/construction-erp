from datetime import timedelta

from django.apps import apps
from django.contrib.auth import get_user_model
from django.db.models import Sum
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.models import ApprovableModel

from .notify import notify


class AlertRun:
    def __init__(self, today):
        self.today = today
        iso = today.isocalendar()
        self.week = f"{iso[0]}-{iso[1]}"
        self.day = today.isoformat()
        self.cache = {}
        self.created = 0

    def users(self, *perms):
        found = {}
        for perm in perms:
            if perm not in self.cache:
                self.cache[perm] = [
                    u for u in get_user_model().objects.filter(is_active=True) if u.has_perm(perm)
                ]
            for user in self.cache[perm]:
                found[user.pk] = user
        return list(found.values())

    def send(self, users, title, message, link, category, key):
        for user in users:
            if notify(user, title, message, link, category, key):
                self.created += 1

    @staticmethod
    def link(app, model, query=""):
        try:
            return reverse(f"admin:{app}_{model}_changelist") + query
        except NoReverseMatch:
            return ""

    # ------------------------------------------------------------ rules
    def tasks(self):
        from .models import Task

        for t in Task.objects.filter(status__in=("open", "in_progress")).select_related(
            "assigned_to", "assigned_by"
        ):
            link = reverse("admin:workflow_task_change", args=[t.pk])
            if t.due_date < self.today:
                who = {t.assigned_to}
                if t.assigned_by:
                    who.add(t.assigned_by)
                days = (self.today - t.due_date).days
                self.send(who, f"Overdue task: {t.title}",
                          f"{t.task_number} was due {t.due_date:%d %b %Y} ({days} day(s) ago).",
                          link, "overdue", f"task-overdue:{t.pk}:{self.week}")
            elif (t.due_date - self.today).days <= 2:
                self.send([t.assigned_to], f"Task due soon: {t.title}",
                          f"{t.task_number} is due {t.due_date:%d %b %Y}.",
                          link, "task", f"task-due:{t.pk}:{t.due_date}")

    def activities(self):
        from planning.models import Activity

        late = Activity.objects.filter(
            actual_finish__isnull=True, planned_finish__lt=self.today, project__status="active"
        ).select_related("project", "responsible", "project__project_manager")
        for a in late:
            who = {u for u in (a.responsible, a.project.project_manager) if u}
            self.send(who, f"Activity overdue: {a.code} {a.name}",
                      f"{a.project.project_number}: planned to finish {a.planned_finish:%d %b %Y}.",
                      reverse("admin:planning_activity_change", args=[a.pk]), "overdue",
                      f"activity-late:{a.pk}:{self.week}")

    def approvals(self):
        for model in apps.get_models():
            if model._meta.abstract or not issubclass(model, ApprovableModel):
                continue
            perm = getattr(model, "approval_permission", None)
            if not perm:
                continue
            count = model.objects.filter(status="submitted").count()
            if count:
                self.send(
                    self.users(perm),
                    f"{count} {model._meta.verbose_name_plural} waiting for approval",
                    "Open the list to review them.",
                    self.link(model._meta.app_label, model._meta.model_name, "?status__exact=submitted"),
                    "approval", f"approval:{model._meta.label_lower}:{self.day}",
                )

    def requisitions(self):
        from requisitions.models import Requisition

        n = Requisition.objects.filter(status__in=("approved", "partially_fulfilled")).count()
        if n:
            self.send(self.users("inventory.post_materialissue"),
                      f"{n} approved requisition(s) waiting to be issued", "",
                      self.link("requisitions", "requisition", "?status__exact=approved"),
                      "stock", f"requisitions-open:{self.day}")

    def finance(self):
        from accounting.models import SupplierInvoice
        from accounting.posting import pending_counts
        from contracts.models import ClientInvoice

        overdue = [i for i in ClientInvoice.objects.all() if i.days_overdue > 0]
        if overdue:
            total = sum((i.balance for i in overdue), 0)
            self.send(self.users("contracts.add_clientreceipt"),
                      f"{len(overdue)} client invoice(s) overdue", f"Total outstanding {total:,.2f}.",
                      self.link("contracts", "clientinvoice"), "finance", f"clients-overdue:{self.day}")
        soon = self.today + timedelta(days=7)
        due = [i for i in SupplierInvoice.objects.filter(status="approved", due_date__lte=soon) if i.balance > 0]
        if due:
            total = sum((i.balance for i in due), 0)
            self.send(self.users("accounting.add_supplierpayment"),
                      f"{len(due)} supplier invoice(s) due within 7 days or overdue",
                      f"Total {total:,.2f}.", self.link("accounting", "supplierinvoice"),
                      "finance", f"suppliers-due:{self.day}")
        waiting = sum(count for _, count in pending_counts())
        if waiting:
            self.send(self.users("accounting.post_to_ledger"),
                      f"{waiting} transaction(s) waiting to be posted to the ledger", "",
                      reverse("admin:accounting_post_pending"), "finance", f"unposted:{self.day}")

    def stock(self):
        from catalogue.models import Material
        from inventory.models import StockBalance

        totals = {
            r["material"]: r["t"]
            for r in StockBalance.objects.values("material").annotate(t=Sum("quantity"))
        }
        low = [
            m for m in Material.objects.filter(is_active=True, reorder_level__gt=0)
            if totals.get(m.pk, 0) <= m.reorder_level
        ]
        if low:
            names = ", ".join(m.name for m in low[:5]) + ("..." if len(low) > 5 else "")
            self.send(self.users("inventory.post_materialissue", "procurement.add_rfq"),
                      f"{len(low)} item(s) at or below their reorder level", names,
                      self.link("catalogue", "material"), "stock", f"reorder:{self.day}")

    def safety(self):
        from projects.models import Project
        from safety.compliance import compliance
        from safety.models import Incident

        rows = [r for r in compliance(Project.objects.filter(status="active"))["rows"] if r["missing"]]
        if rows:
            text = "; ".join(f"{r['project'].project_number}: {len(r['missing'])} day(s)" for r in rows[:6])
            self.send(self.users("safety.add_dailysafetyrecord"), "Missing daily safety records",
                      text, reverse("admin:safety_compliance"), "safety", f"safety-missing:{self.day}")
        old = Incident.objects.exclude(status="closed").filter(
            incident_date__lte=self.today - timedelta(days=7)
        ).count()
        if old:
            self.send(self.users("safety.close_incident"),
                      f"{old} incident(s) open for more than a week", "",
                      self.link("safety", "incident", "?status__exact=reported"), "safety",
                      f"incidents-open:{self.week}")

    def compliance(self):
        from contracts.models import ContractNotice, ContractObligation
        from equipment.models import Equipment
        from hr.models import EmployeeDocument
        from subcontractors.models import Subcontractor

        soon = self.today + timedelta(days=30)
        docs = EmployeeDocument.objects.filter(expiry_date__lte=soon).count()
        if docs:
            self.send(self.users("hr.change_employee"),
                      f"{docs} employee document(s) expired or expiring within 30 days", "",
                      self.link("hr", "employee"), "compliance", f"employee-docs:{self.week}")
        subs = [
            s for s in Subcontractor.objects.filter(status="active")
            if s.compliance_issues()
            or (s.licence_expiry and s.licence_expiry <= soon)
            or (s.insurance_expiry and s.insurance_expiry <= soon)
        ]
        if subs:
            self.send(self.users("subcontractors.change_subcontractor"),
                      f"{len(subs)} subcontractor(s) with expired or expiring compliance",
                      ", ".join(s.name for s in subs[:5]),
                      self.link("subcontractors", "subcontractor"), "compliance",
                      f"subcontractor-compliance:{self.week}")
        gear = [
            e for e in Equipment.objects.exclude(status="out")
            if e.insurance_expired or e.service_overdue
            or (e.insurance_expiry and e.insurance_expiry <= soon)
        ]
        if gear:
            self.send(self.users("equipment.change_equipment"),
                      f"{len(gear)} equipment item(s) with insurance or service due",
                      ", ".join(e.name for e in gear[:5]), self.link("equipment", "equipment"),
                      "compliance", f"equipment-due:{self.week}")
        notices = ContractNotice.objects.filter(
            responded=False, response_due__isnull=False,
            response_due__lte=self.today + timedelta(days=3),
        ).count()
        if notices:
            self.send(self.users("contracts.change_clientcontract"),
                      f"{notices} contract notice(s) need a response soon", "",
                      self.link("contracts", "clientcontract"), "compliance", f"notices-due:{self.day}")
        for ob in ContractObligation.objects.filter(
            completed=False, due_date__isnull=False,
            due_date__lte=self.today + timedelta(days=7), responsible__isnull=False,
        ).select_related("responsible", "contract"):
            self.send([ob.responsible], f"Contract obligation due: {ob.description[:80]}",
                      f"{ob.contract.contract_number}, due {ob.due_date:%d %b %Y}.",
                      self.link("contracts", "clientcontract"), "compliance",
                      f"obligation:{ob.pk}:{self.week}")


def run_alerts(today=None):
    run = AlertRun(today or timezone.localdate())
    errors = []
    for name in ("tasks", "activities", "approvals", "requisitions", "finance",
                 "stock", "safety", "compliance"):
        try:
            getattr(run, name)()
        except Exception as exc:  # one failing check must not stop the others
            errors.append(f"{name}: {exc}")
    return run.created, errors