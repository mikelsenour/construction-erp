from datetime import timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from accounting import reports as acc
from accounting.models import Account, SupplierInvoice, SupplierPayment
from catalogue.models import Material
from contracts.models import ClientContract, ClientInvoice, ClientReceipt, ClientVariation
from contracts.receivables import ageing as client_ageing
from costcontrol.models import CostEntry
from costcontrol.reports import cost_report
from equipment.models import Equipment, EquipmentUsage, MaintenanceRecord
from hr.models import AttendanceLine, Payslip
from inventory.models import (
    GRNLine, StockBalance, StockMovement, StoreTransfer, SupplierClaim,
)
from planning.gantt import analyse
from planning.models import Activity
from procurement.models import RFQ, PurchaseOrder
from projects.access import projects_for_user
from quality.models import InspectionRequest, MaterialTest, NonConformance
from requisitions.models import Requisition
from safety.models import DailySafetyRecord, Incident, IncidentAction
from sitework.models import SiteDiary
from subcontractors.models import (
    Subcontract, SubcontractApplication, SubcontractPayment, SubcontractVariation,
)

from .framework import T, doc, need_project, report

ZERO = Decimal("0")


def scope(p):
    qs = projects_for_user(p.user)
    return qs.filter(pk=p.project.pk) if p.project else qs


def short(text, n=70):
    text = (text or "").replace("\n", " ")
    return text if len(text) <= n else text[: n - 3] + "..."


# ======================================================================= PROJECT
@report("project_summary", "Project summary", "Project", "costcontrol.view_projectbudget",
        ("project",), "Key figures for one project")
def project_summary(p):
    if not p.project:
        return need_project("Project summary")
    pr = p.project
    cr = cost_report(pr)
    contract = getattr(pr, "client_contract", None)
    rows = [
        ("Client", pr.client.name), ("Status", pr.get_status_display()),
        ("Type", pr.get_project_type_display()), ("Project manager", pr.project_manager or "-"),
        ("Planned start", pr.planned_start), ("Planned completion", pr.planned_completion),
        ("Revised completion (contract)",
         contract.revised_completion_date if contract and contract.status == "approved" else None),
        ("Contract sum (revised)", cr["contract"]),
        ("Approved budget", cr["totals"]["budget"]),
        ("Actual cost to date", cr["totals"]["actual"]),
        ("Overall progress (%)", cr["progress"]),
        ("Forecast final cost", cr["forecast"]),
        ("Forecast margin", cr["forecast_margin"]),
        ("Invoiced to the client", cr["invoiced"]), ("Received from the client", cr["received"]),
        ("Still owed by the client", cr["receivable"]),
        ("Open non-conformance reports", NonConformance.objects.filter(project=pr).exclude(status="closed").count()),
        ("Incidents not yet closed", Incident.objects.filter(project=pr).exclude(status="closed").count()),
    ]
    return doc(f"Project summary: {pr}", [T("", ["Item", "Value"], rows)], cr["note"])


@report("project_progress", "Project progress", "Project", "planning.view_activity", ("project",))
def project_progress(p):
    if not p.project:
        return need_project("Project progress")
    acts = Activity.objects.filter(project=p.project).select_related("phase", "responsible").order_by(
        "phase__sort_order", "sequence"
    )
    rows = [[a.code, a.name, a.responsible or "-", a.progress_status, a.planned_start,
             a.planned_finish, a.completed_quantity, a.planned_quantity - a.completed_quantity,
             a.percent_complete] for a in acts]
    return doc(f"Project progress: {p.project}", [T(
        "", ["Code", "Activity", "Responsible", "Status", "Planned start", "Planned finish",
             "Done", "Remaining", "Done %"], rows, text=4)])


@report("programme", "Planned against actual programme", "Project", "planning.view_activity", ("project",))
def programme(p):
    if not p.project:
        return need_project("Planned against actual programme")
    acts = list(Activity.objects.filter(project=p.project).prefetch_related("predecessors", "successors")
                .select_related("phase").order_by("phase__sort_order", "sequence"))
    info = analyse(acts, timezone.localdate()) if acts else {}
    rows = [[a.code, a.name, a.planned_start, a.planned_finish, a.baseline_finish,
             info[a.pk]["forecast_finish"], (info[a.pk]["forecast_finish"] - a.planned_finish).days,
             info[a.pk]["float"], info[a.pk]["critical"]] for a in acts]
    return doc(f"Planned against actual programme: {p.project}", [T(
        "", ["Code", "Activity", "Planned start", "Planned finish", "Baseline finish",
             "Forecast finish", "Slip (days)", "Float (days)", "Critical"], rows, text=2)])


@report("milestones", "Milestone status", "Project", "planning.view_activity", ("project",))
def milestones(p):
    if not p.project:
        return need_project("Milestone status")
    rows = [[a.code, a.name, a.progress_status, a.planned_finish] for a in
            Activity.objects.filter(project=p.project, is_milestone=True).order_by("planned_finish")]
    return doc(f"Milestone status: {p.project}", [T("", ["Code", "Milestone", "Status", "Planned date"], rows, 3)])


@report("site_diary", "Site diary report", "Project", "sitework.view_sitediary", ("project", "from", "to"))
def site_diary(p):
    diaries = SiteDiary.objects.filter(
        project__in=scope(p), diary_date__range=(p.start, p.end)
    ).select_related("project").order_by("-diary_date")
    rows = [[d.diary_date, d.diary_number, d.project.project_number, d.get_weather_display(),
             d.get_status_display(), short(d.activities_summary), short(d.delays),
             sum(l.workers for l in d.labour_lines.all())] for d in diaries]
    return doc("Site diary report", [T("", ["Date", "Diary", "Project", "Weather", "Status",
                                           "Activities", "Delays", "People on site"], rows, text=7)])


@report("variations", "Variation report", "Project", "contracts.view_clientvariation", ("project",))
def variations(p):
    client = [[v.variation_number, v.contract.project.project_number, v.title, v.get_status_display(),
               v.amount, v.time_extension_days] for v in ClientVariation.objects.filter(
        contract__project__in=scope(p)).select_related("contract__project")]
    sub = [[v.variation_number, v.subcontract.project.project_number, v.subcontract.subcontractor.name,
            v.description, v.get_status_display(), v.amount] for v in SubcontractVariation.objects.filter(
        subcontract__project__in=scope(p)).select_related("subcontract__project", "subcontract__subcontractor")]
    return doc("Variation report", [
        T("Client variations", ["Number", "Project", "Title", "Status", "Price change", "Days added"], client, 4),
        T("Subcontract variations", ["Number", "Project", "Subcontractor", "Description", "Status", "Amount"], sub, 5),
    ])


@report("delays", "Project delay report", "Project", "planning.view_activity", ("project", "from", "to"))
def delays(p):
    delayed = [a for a in Activity.objects.filter(project__in=scope(p)).select_related("project")
               if a.progress_status.startswith("Delayed")]
    rows = [[a.project.project_number, a.code, a.name, a.progress_status, a.planned_finish] for a in delayed]
    notes = [[d.diary_date, d.project.project_number, d.diary_number, short(d.delays, 120)]
             for d in SiteDiary.objects.filter(project__in=scope(p), diary_date__range=(p.start, p.end))
             .exclude(delays="").select_related("project")]
    return doc("Project delay report", [
        T("Delayed activities", ["Project", "Code", "Activity", "Status", "Planned finish"], rows, 4),
        T("Delays recorded in site diaries", ["Date", "Project", "Diary", "Reason recorded"], notes, 4),
    ])


# ===================================================================== FINANCIAL
@report("budget_vs_actual", "Budget against actual", "Financial", "costcontrol.view_projectbudget", ("project",))
def budget_vs_actual(p):
    if not p.project:
        return need_project("Budget against actual")
    cr = cost_report(p.project)
    rows = [[r["label"], r["budget"], r["actual"], r["variance"], r["pct"] if r["pct"] is not None else "",
             "OVERRUN" if r["over"] else ""] for r in cr["rows"]]
    t = cr["totals"]
    rows.append(["Total", t["budget"], t["actual"], t["variance"], t["pct"] if t["pct"] is not None else "", ""])
    return doc(f"Budget against actual: {p.project}",
               [T("", ["Category", "Budget", "Actual", "Variance", "% used", ""], rows, bold_last=True)], cr["note"])


@report("profitability", "Project profitability", "Financial", "costcontrol.view_projectbudget", ())
def profitability(p):
    rows, totals = [], [ZERO] * 5
    for pr in scope(p).exclude(status="cancelled"):
        cr = cost_report(pr)
        contract, margin = cr["contract"], cr["forecast_margin"]
        pct = (margin / contract * 100) if contract else ZERO
        rows.append([str(pr), pr.get_status_display(), contract, cr["totals"]["budget"],
                     cr["totals"]["actual"], cr["forecast"], margin, pct])
        for i, v in enumerate((contract, cr["totals"]["budget"], cr["totals"]["actual"], cr["forecast"], margin)):
            totals[i] += v
    rows.append(["Total", "", *totals, ""])
    return doc("Project profitability", [T(
        "", ["Project", "Status", "Contract (revised)", "Budget", "Actual cost",
             "Forecast final cost", "Forecast margin", "Margin %"], rows, 2, bold_last=True)])


@report("client_balances", "Client outstanding balances", "Financial", "contracts.view_clientinvoice", ())
def client_balances(p):
    data = client_ageing(ClientInvoice.objects.filter(contract__project__in=scope(p)))
    rows = [[r["client"].name, *r["cells"], r["total"]] for r in data["rows"]]
    if rows:
        rows.append(["Total", *data["totals"], data["grand_total"]])
    return doc("Client outstanding balances", [T("", ["Client", *data["labels"], "Total"], rows, bold_last=True)])


@report("payables_balances", "Supplier and subcontractor balances", "Financial", "accounting.view_journalentry", ())
def payables_balances(p):
    return acc.ap_ageing()


@report("payment_history", "Payment history", "Financial", "accounting.view_supplierpayment", ("from", "to"))
def payment_history(p):
    rows = []
    for r in ClientReceipt.objects.filter(receipt_date__range=(p.start, p.end),
                                          invoice__contract__project__in=scope(p)).select_related("invoice__contract__project"):
        rows.append((r.receipt_date, "Client receipt", r.receipt_number, r.invoice.client.name,
                     r.invoice.contract.project.project_number, r.get_method_display(), r.amount, None))
    for s in SupplierPayment.objects.filter(payment_date__range=(p.start, p.end)).select_related("invoice__supplier"):
        rows.append((s.payment_date, "Supplier payment", s.invoice.invoice_number, s.invoice.supplier.name,
                     "-", s.get_method_display(), None, s.amount))
    for s in SubcontractPayment.objects.filter(payment_date__range=(p.start, p.end),
                                               application__subcontract__project__in=scope(p)).select_related(
            "application__subcontract__subcontractor", "application__subcontract__project"):
        c = s.application.subcontract
        rows.append((s.payment_date, "Subcontractor payment", s.application.application_number,
                     c.subcontractor.name, c.project.project_number, s.get_method_display(), None, s.amount))
    rows.sort(key=lambda r: r[0])
    return doc("Payment history", [T("", ["Date", "Type", "Reference", "Party", "Project", "Method",
                                         "Money in", "Money out"], rows, 6)])


@report("retention", "Retention report", "Financial", "contracts.view_clientcontract", ())
def retention(p):
    held = [[c.contract_number, c.project.project_number, c.revised_sum, c.retention_held]
            for c in ClientContract.objects.filter(project__in=scope(p), status="approved").select_related("project")]
    owed = [[s.subcontract_number, s.subcontractor.name, s.project.project_number, s.retention_held]
            for s in Subcontract.objects.filter(project__in=scope(p), status__in=("approved", "completed"))
            .select_related("project", "subcontractor")]
    return doc("Retention report", [
        T("Retention held by clients (owed to us)", ["Contract", "Project", "Revised contract sum", "Retention held"], held, 2),
        T("Retention we hold from subcontractors (owed by us)", ["Subcontract", "Subcontractor", "Project", "Retention held"], owed, 3),
    ])


@report("cash_forecast", "Cash-flow forecast (8 weeks)", "Financial", "accounting.view_journalentry", ())
def cash_forecast(p):
    today = timezone.localdate()
    receipts, payments = [ZERO] * 8, [ZERO] * 8

    def slot(due):
        return 0 if due <= today + timedelta(days=6) else min((due - today).days // 7, 7)

    for inv in ClientInvoice.objects.filter(contract__project__in=scope(p)):
        if inv.balance > 0:
            receipts[slot(inv.due_date)] += inv.balance
    for inv in SupplierInvoice.objects.filter(status="approved"):
        if inv.balance > 0:
            payments[slot(inv.due_date)] += inv.balance
    for app in SubcontractApplication.objects.filter(status="approved").select_related("subcontract"):
        if app.balance > 0:
            payments[slot(app.period_end + timedelta(days=app.subcontract.payment_terms_days))] += app.balance
    cash = sum((a.balance() for a in Account.objects.filter(Q(is_bank=True) | Q(role="cash"))), ZERO)
    rows, running = [], cash
    for i in range(8):
        running += receipts[i] - payments[i]
        rows.append([today + timedelta(days=7 * i), receipts[i], payments[i], receipts[i] - payments[i], running])
    return doc("Cash-flow forecast (8 weeks)", [T("", ["Week starting", "Expected receipts",
                                                       "Expected payments", "Net", "Projected cash"], rows)],
               f"Starts from cash and bank balances of {cash:,.2f}. Overdue items fall in week 1. "
               f"Payroll and unplanned costs are not included.")


@report("trial_balance", "Trial balance", "Financial", "accounting.view_journalentry", ("as_at",))
def trial_balance(p):
    return acc.trial_balance(p.as_at)


@report("profit_and_loss", "Profit and loss", "Financial", "accounting.view_journalentry", ("project", "from", "to"))
def profit_and_loss(p):
    return acc.profit_and_loss(p.start, p.end, p.project)


@report("balance_sheet", "Balance sheet", "Financial", "accounting.view_journalentry", ("as_at",))
def balance_sheet(p):
    return acc.balance_sheet(p.as_at)


@report("cash_flow", "Cash flow statement", "Financial", "accounting.view_journalentry", ("from", "to"))
def cash_flow(p):
    return acc.cash_flow(p.start, p.end)


@report("general_ledger", "General ledger", "Financial", "accounting.view_journalentry", ("account", "from", "to"))
def general_ledger(p):
    return acc.general_ledger(p.account, p.start, p.end) if p.account else doc("General ledger", [], "Choose an account.")


@report("control_check", "Control account check", "Financial", "accounting.view_journalentry", ())
def control_check(p):
    return acc.control_check()


# ============================================================ PROCUREMENT & INVENTORY
@report("requisitions", "Requisition status", "Procurement and inventory", "requisitions.view_requisition",
        ("project", "from", "to"))
def requisitions(p):
    rows = [[r.requisition_number, r.project.project_number, r.requested_by or "-", r.get_urgency_display(),
             r.get_status_display(), r.required_date, r.lines.count()]
            for r in Requisition.objects.filter(project__in=scope(p), created_at__date__range=(p.start, p.end))
            .select_related("project", "requested_by")]
    return doc("Requisition status", [T("", ["Number", "Project", "Requested by", "Urgency", "Status",
                                            "Required by", "Lines"], rows, 5)])


@report("po_register", "Purchase order register", "Procurement and inventory", "procurement.view_purchaseorder",
        ("from", "to"))
def po_register(p):
    rows = [[o.po_number, o.supplier.name, o.get_status_display(), o.order_date, o.delivery_date, o.total]
            for o in PurchaseOrder.objects.filter(order_date__range=(p.start, p.end)).select_related("supplier")]
    return doc("Purchase order register", [T("", ["Order", "Supplier", "Status", "Order date",
                                                  "Delivery date", "Total (incl. VAT)"], rows, 3)])


@report("quotation_comparison", "Quotation comparison", "Procurement and inventory", "procurement.view_rfq",
        ("from", "to"))
def quotation_comparison(p):
    rows = []
    for rfq in RFQ.objects.filter(created_at__date__range=(p.start, p.end)):
        for q in rfq.quotations.select_related("supplier"):
            chosen = rfq.selected_quotation_id == q.pk
            rows.append([rfq.rfq_number, rfq.title, q.supplier.name, "Selected" if chosen else "",
                         "Yes" if q.is_complete else "No", q.total, q.delivery_days, q.payment_terms_days,
                         q.quality_rating or ""])
    return doc("Quotation comparison", [T("", ["RFQ", "Title", "Supplier", "Outcome", "Complete",
                                               "Total (excl. VAT)", "Delivery (days)", "Terms (days)",
                                               "Quality"], rows, 5)])


@report("goods_received", "Goods received", "Procurement and inventory", "inventory.view_goodsreceivednote",
        ("from", "to"))
def goods_received(p):
    rows = [[l.grn.received_date, l.grn.grn_number, l.grn.purchase_order.supplier.name, l.po_line.material.name,
             l.delivered_quantity, l.accepted_quantity, l.rejected_quantity]
            for l in GRNLine.objects.filter(grn__status="posted", grn__received_date__range=(p.start, p.end))
            .select_related("grn__purchase_order__supplier", "po_line__material")]
    return doc("Goods received", [T("", ["Date", "GRN", "Supplier", "Material", "Delivered",
                                         "Accepted", "Rejected"], rows, 4)])


@report("stock_balance", "Stock balances", "Procurement and inventory", "inventory.view_stockbalance", ())
def stock_balance(p):
    bals = StockBalance.objects.filter(quantity__gt=0).select_related("store", "material__unit")
    rows = [[b.store.code, b.material.material_code, b.material.name, b.material.unit.code,
             b.quantity, b.average_cost, b.value] for b in bals]
    rows.append(["Total", "", "", "", "", "", sum((b.value for b in bals), ZERO)])
    return doc("Stock balances", [T("", ["Store", "Code", "Material", "Unit", "Quantity",
                                         "Average cost", "Value"], rows, 4, bold_last=True)])


@report("stock_movements", "Stock movements", "Procurement and inventory", "inventory.view_stockmovement",
        ("project", "from", "to"))
def stock_movements(p):
    qs = StockMovement.objects.filter(movement_date__range=(p.start, p.end))
    if p.project:
        qs = qs.filter(project=p.project)
    rows = [[m.movement_date, m.store.code, m.material.name, m.get_movement_type_display(),
             m.document_number, m.quantity, m.unit_cost, m.value]
            for m in qs.select_related("store", "material")]
    return doc("Stock movements", [T("", ["Date", "Store", "Material", "Type", "Document", "Quantity",
                                          "Unit cost", "Value"], rows, 5)])


@report("stock_valuation", "Stock valuation", "Procurement and inventory", "inventory.view_stockbalance", ())
def stock_valuation(p):
    by_store, by_category = {}, {}
    for b in StockBalance.objects.select_related("store", "material__category"):
        by_store[str(b.store)] = by_store.get(str(b.store), ZERO) + b.value
        by_category[b.material.category.name] = by_category.get(b.material.category.name, ZERO) + b.value
    return doc("Stock valuation", [
        T("By store", ["Store", "Value"], sorted(by_store.items()) + [("Total", sum(by_store.values(), ZERO))], bold_last=True),
        T("By category", ["Category", "Value"], sorted(by_category.items()) + [("Total", sum(by_category.values(), ZERO))], bold_last=True),
    ], "Weighted average cost, as in the stock ledger.")


@report("material_consumption", "Material consumption by project", "Procurement and inventory",
        "inventory.view_stockmovement", ("project", "from", "to"))
def material_consumption(p):
    totals = {}
    qs = StockMovement.objects.filter(movement_type__in=("issue", "return"), project__in=scope(p),
                                      movement_date__range=(p.start, p.end)).select_related("project", "material__unit")
    for m in qs:
        key = (m.project.project_number, m.material.name, m.material.unit.code)
        q, c = totals.get(key, (ZERO, ZERO))
        totals[key] = (q - m.quantity, c - m.quantity * m.unit_cost)
    rows = [[*k, q, c] for k, (q, c) in sorted(totals.items()) if q or c]
    return doc("Material consumption by project", [T("", ["Project", "Material", "Unit",
                                                          "Net quantity", "Cost"], rows, 3)])


@report("reorder", "Reorder and shortage list", "Procurement and inventory", "inventory.view_stockbalance", ())
def reorder(p):
    totals = {}
    for b in StockBalance.objects.all():
        totals[b.material_id] = totals.get(b.material_id, ZERO) + b.quantity
    rows = []
    for m in Material.objects.filter(is_active=True).select_related("category", "unit"):
        qty = totals.get(m.pk, ZERO)
        if qty <= 0 and (m.reorder_level > 0 or m.minimum_stock_level > 0):
            status = "NOT IN STOCK"
        elif m.reorder_level > 0 and qty <= m.reorder_level:
            status = "At or below reorder level"
        else:
            continue
        rows.append([m.material_code, m.name, m.category.name, status, qty, m.reorder_level, m.minimum_stock_level])
    return doc("Reorder and shortage list", [T("", ["Code", "Material", "Category", "Status", "In stock",
                                                    "Reorder level", "Minimum"], rows, 4)])


# ================================================================ WORKFORCE & EQUIPMENT
@report("attendance", "Employee attendance", "Workforce and equipment", "hr.view_dailyattendance",
        ("project", "from", "to"))
def attendance(p):
    summary = {}
    for l in AttendanceLine.objects.filter(date__range=(p.start, p.end), register__status="approved",
                                          register__project__in=scope(p)).select_related("employee"):
        s = summary.setdefault(l.employee.full_name, [0, 0, 0, ZERO])
        if l.status == "present":
            s[0] += 1
            s[3] += l.overtime_hours
        elif l.status in ("paid_leave", "sick"):
            s[1] += 1
        elif l.status in ("unpaid_leave", "absent"):
            s[2] += 1
    rows = [[name, *vals] for name, vals in sorted(summary.items())]
    return doc("Employee attendance", [T("", ["Employee", "Days present", "Paid leave / sick",
                                              "Unpaid / absent", "Overtime hours"], rows)],
               "Only approved attendance registers are counted.")


@report("labour_costs", "Project labour hours and costs", "Workforce and equipment",
        "costcontrol.view_costentry", ("project", "from", "to"))
def labour_costs(p):
    hours, cost = {}, {}
    for l in AttendanceLine.objects.filter(date__range=(p.start, p.end), register__status="approved",
                                          status="present", register__project__in=scope(p)).select_related("register__project"):
        hours[l.register.project] = hours.get(l.register.project, ZERO) + l.hours_worked
    for e in CostEntry.objects.filter(category="labour", entry_date__range=(p.start, p.end),
                                      project__in=scope(p)).select_related("project"):
        cost[e.project] = cost.get(e.project, ZERO) + e.amount
    rows = [[str(pr), hours.get(pr, ZERO), cost.get(pr, ZERO)] for pr in sorted(set(hours) | set(cost), key=str)]
    return doc("Project labour hours and costs", [T("", ["Project", "Hours worked", "Labour cost posted"], rows)])


@report("overtime", "Overtime report", "Workforce and equipment", "hr.view_payslip", ("project", "from", "to"))
def overtime(p):
    hours, pay = {}, {}
    for l in AttendanceLine.objects.filter(date__range=(p.start, p.end), register__status="approved",
                                          overtime_hours__gt=0, register__project__in=scope(p)).select_related("employee"):
        hours[l.employee.full_name] = hours.get(l.employee.full_name, ZERO) + l.overtime_hours
    for s in Payslip.objects.filter(run__status="approved", run__period_start__lte=p.end,
                                    run__period_end__gte=p.start).select_related("employee"):
        pay[s.employee.full_name] = pay.get(s.employee.full_name, ZERO) + s.overtime_pay
    rows = [[n, hours.get(n, ZERO), pay.get(n, ZERO)] for n in sorted(set(hours) | set(pay))]
    return doc("Overtime report", [T("", ["Employee", "Overtime hours", "Overtime pay (approved payroll)"], rows)])


@report("equipment_utilisation", "Equipment utilisation", "Workforce and equipment",
        "equipment.view_equipmentusage", ("project", "from", "to"))
def equipment_utilisation(p):
    totals = {}
    for u in EquipmentUsage.objects.filter(usage_date__range=(p.start, p.end), project__in=scope(p)).select_related(
            "equipment", "project"):
        key = (u.equipment.name, u.project.project_number)
        h, f, c = totals.get(key, (ZERO, ZERO, ZERO))
        totals[key] = (h + u.hours_used * u.units_used, f + u.fuel_litres, c + u.cost)
    rows = [[*k, *v] for k, v in sorted(totals.items())]
    return doc("Equipment utilisation", [T("", ["Equipment", "Project", "Unit-hours", "Fuel (litres)", "Charged cost"], rows, 2)])


@report("maintenance", "Equipment maintenance history", "Workforce and equipment",
        "equipment.view_maintenancerecord", ("from", "to"))
def maintenance(p):
    rows = [[m.record_date, m.equipment.name, m.get_kind_display(), m.description, m.get_status_display(),
             m.cost, m.downtime_hours] for m in MaintenanceRecord.objects.filter(
        record_date__range=(p.start, p.end)).select_related("equipment")]
    return doc("Equipment maintenance history", [T("", ["Date", "Equipment", "Kind", "Description",
                                                        "Status", "Cost", "Downtime (hours)"], rows, 5)])


@report("hire_costs", "Equipment hire costs", "Workforce and equipment", "equipment.view_equipment", ())
def hire_costs(p):
    items = Equipment.objects.filter(ownership="hired").select_related("supplier")
    rows = [[e.name, e.supplier or "-", e.quantity, e.hire_rate, e.hire_days, e.hire_charge] for e in items]
    rows.append(["Total", "", "", "", "", sum((e.hire_charge for e in items), ZERO)])
    return doc("Equipment hire costs", [T("", ["Equipment", "Supplier", "Units", "Rate per unit per day",
                                               "Days", "Hire charge to date"], rows, 2, bold_last=True)])


@report("subcontractor_performance", "Subcontractor progress and performance", "Workforce and equipment",
        "subcontractors.view_subcontract", ("project",))
def subcontractor_performance(p):
    rows = []
    for s in Subcontract.objects.filter(project__in=scope(p)).select_related("subcontractor", "project"):
        last = SubcontractApplication.objects.filter(subcontract=s, status="approved").order_by("-sequence").first()
        pct = (last.gross_to_date / s.revised_amount * 100) if last and s.revised_amount else ZERO
        rating = s.subcontractor.average_rating
        rows.append([s.subcontract_number, s.subcontractor.name, s.project.project_number, s.get_status_display(),
                     s.revised_amount, pct, s.certified_total, s.paid_total, s.retention_held,
                     rating if rating is not None else ""])
    return doc("Subcontractor progress and performance", [T(
        "", ["Subcontract", "Subcontractor", "Project", "Status", "Revised amount", "Valued %",
             "Certified (incl. VAT)", "Paid", "Retention held", "Rating"], rows, 4)])


# ===================================================================== QUALITY & SAFETY
@report("inspections", "Inspection register", "Quality and safety", "quality.view_inspectionrequest",
        ("project", "from", "to"))
def inspections(p):
    rows = [[i.request_number, i.project.project_number, i.get_inspection_type_display(), i.location,
             i.get_status_display(), i.hold_point, i.planned_date, i.inspector or "-"]
            for i in InspectionRequest.objects.filter(project__in=scope(p), request_date__range=(p.start, p.end))
            .select_related("project", "inspector")]
    return doc("Inspection register", [T("", ["Number", "Project", "Type", "Location", "Status",
                                              "Hold point", "Planned", "Inspector"], rows, 5)])


@report("test_results", "Material test results", "Quality and safety", "quality.view_materialtest",
        ("project", "from", "to"))
def test_results(p):
    rows = [[t.sample_date, t.project.project_number, t.get_test_type_display(), t.element,
             t.outcome, t.result_value, t.min_value, t.max_value, t.unit]
            for t in MaterialTest.objects.filter(project__in=scope(p), sample_date__range=(p.start, p.end))
            .select_related("project")]
    return doc("Material test results", [T("", ["Date", "Project", "Test", "Element", "Outcome",
                                                "Result", "Minimum", "Maximum", "Unit"], rows, 5)])


@report("failed_checks", "Failed inspections and tests", "Quality and safety", "quality.view_materialtest",
        ("project", "from", "to"))
def failed_checks(p):
    bad_tests = [t for t in MaterialTest.objects.filter(project__in=scope(p), sample_date__range=(p.start, p.end))
                 .select_related("project") if t.outcome in ("Failed", "Overdue (result missing)")]
    rows = [[t.sample_date, t.project.project_number, t.get_test_type_display(), t.element, t.outcome, t.result_value]
            for t in bad_tests]
    rejected = [[i.request_number, i.project.project_number, i.get_inspection_type_display(), i.location, i.decided_at]
                for i in InspectionRequest.objects.filter(project__in=scope(p), status="rejected",
                                                          request_date__range=(p.start, p.end)).select_related("project")]
    return doc("Failed inspections and tests", [
        T("Failed or missing test results", ["Date", "Project", "Test", "Element", "Outcome", "Result"], rows, 5),
        T("Rejected inspections", ["Number", "Project", "Type", "Location", "Decided"], rejected, 4),
    ])


@report("ncr_report", "Non-conformance reports", "Quality and safety", "quality.view_nonconformance",
        ("project", "from", "to"))
def ncr_report(p):
    rows = [[n.ncr_number, n.project.project_number, n.get_defect_type_display(), n.get_severity_display(),
             n.location, n.get_status_display(), n.due_date, n.is_overdue, n.recurrence_count]
            for n in NonConformance.objects.filter(project__in=scope(p), raised_date__range=(p.start, p.end))
            .select_related("project")]
    return doc("Non-conformance reports", [T("", ["Number", "Project", "Defect", "Severity", "Location",
                                                  "Status", "Due", "Overdue", "Earlier same-type"], rows, 6)])


@report("safety_records", "Daily safety records", "Quality and safety", "safety.view_dailysafetyrecord",
        ("project", "from", "to"))
def safety_records(p):
    rows = [[r.record_date, r.project.project_number, r.total_headcount, r.people_treated,
             r.toolbox_talk_held, r.first_aid_kit_checked, r.ppe_checked]
            for r in DailySafetyRecord.objects.filter(project__in=scope(p), record_date__range=(p.start, p.end))
            .select_related("project")]
    return doc("Daily safety records", [T("", ["Date", "Project", "People on site", "People treated",
                                              "Toolbox talk", "First-aid kit checked", "PPE checked"], rows, 2)])


@report("incidents", "Incident register", "Quality and safety", "safety.view_incident", ("project", "from", "to"))
def incidents(p):
    rows = [[i.incident_number, i.incident_date, i.project.project_number, i.get_category_display(),
             i.injured_name or "-", i.get_worker_level_display() or "-", i.referred,
             i.get_treatment_paid_by_display(), i.company_cost, i.lost_days, i.get_status_display()]
            for i in Incident.objects.filter(project__in=scope(p), incident_date__range=(p.start, p.end))
            .select_related("project", "worker")]
    return doc("Incident register", [T("", ["Number", "Date", "Project", "Category", "Person", "Level",
                                            "Forwarded", "Treatment paid by", "Company cost", "Days off",
                                            "Status"], rows, 8)])


@report("outstanding_actions", "Outstanding corrective actions", "Quality and safety",
        "safety.view_incidentaction", ("project",))
def outstanding_actions(p):
    inc = [[a.incident.incident_number, a.incident.project.project_number, a.description,
            a.responsible or "-", a.due_date] for a in IncidentAction.objects.filter(
        completed=False, incident__project__in=scope(p)).exclude(incident__status="closed")
        .select_related("incident__project", "responsible")]
    ncr = [[n.ncr_number, n.project.project_number, n.get_defect_type_display(), n.responsible or "-", n.due_date]
           for n in NonConformance.objects.filter(project__in=scope(p)).exclude(status="closed")
           .select_related("project", "responsible")]
    return doc("Outstanding corrective actions", [
        T("Incident actions not yet complete", ["Incident", "Project", "Action", "Responsible", "Due"], inc, 4),
        T("Open non-conformance reports", ["NCR", "Project", "Defect", "Responsible", "Due"], ncr, 4),
    ])


@report("damaged_lost", "Damaged, lost and rejected items", "Quality and safety", "inventory.view_stockmovement",
        ("from", "to"))
def damaged_lost(p):
    written_off = [[m.movement_date, m.document_number, m.store.code, m.material.name, m.remarks,
                    -m.quantity, m.unit_cost, -m.value]
                   for m in StockMovement.objects.filter(movement_type="adjustment_out",
                                                         movement_date__range=(p.start, p.end))
                   .select_related("store", "material")]
    short_rows = []
    for t in StoreTransfer.objects.filter(status="received", transfer_date__range=(p.start, p.end)).select_related(
            "from_store", "to_store"):
        for l in t.lines.select_related("material"):
            gap = l.quantity - (l.received_quantity or ZERO)
            if gap > 0:
                short_rows.append([t.transfer_date, t.transfer_number, f"{t.from_store.code} to {t.to_store.code}",
                                   l.material.name, l.quantity, l.received_quantity or ZERO, gap, gap * l.unit_cost])
    claims = [[c.created_at, c.supplier.name, c.grn.grn_number, c.material.name, c.get_reason_display(),
               c.quantity, c.get_status_display()]
              for c in SupplierClaim.objects.filter(created_at__date__range=(p.start, p.end))
              .select_related("supplier", "grn", "material")]
    return doc("Damaged, lost and rejected items", [
        T("Stock written off (damaged, lost, expired and other adjustments)",
          ["Date", "Document", "Store", "Material", "Reason", "Quantity", "Unit cost", "Value"], written_off, 5),
        T("Shortages on transfers between stores",
          ["Date", "Transfer", "Stores", "Material", "Sent", "Received", "Short", "Value"], short_rows, 4),
        T("Rejected deliveries (supplier claims)",
          ["Date", "Supplier", "GRN", "Material", "Reason", "Quantity", "Claim status"], claims, 5),
    ])

from handover.models import FinalAccount, ProjectHandover  # noqa: E402


@report("final_report", "Final project report", "Project", "handover.view_projecthandover", ("project",))
def final_report(p):
    if not p.project:
        return need_project("Final project report")
    pr = p.project
    handover = ProjectHandover.objects.filter(project=pr).first()
    if handover is None:
        return doc(f"Final project report: {pr}", [], "No handover has been recorded for this project yet.")
    tables = [T("Project", ["Item", "Value"], [
        ("Client", pr.client.name), ("Status", pr.get_status_display()),
        ("Practical completion", handover.practical_completion_date),
        ("Handed over", handover.handover_date),
        ("Defects liability ends", handover.defects_liability_end),
        ("Closed", handover.closed_at),
    ])]
    final = getattr(handover, "final_account", None)
    if final and final.figures:
        f = final.figures
        labels = [("original_sum", "Original contract sum"), ("variations", "Approved variations"),
                  ("revised_sum", "Revised contract sum"), ("certified_value", "Final certified value"),
                  ("client_retention", "Retention held by the client"), ("invoiced", "Invoiced"),
                  ("received", "Received"), ("client_balance", "Client balance due"),
                  ("total_cost", "Total project cost"), ("result", "Result")]
        tables.append(T(f"Final account ({final.get_status_display()})", ["Item", "Amount"],
                        [(label, Decimal(f[key])) for key, label in labels]))
        tables.append(T("Subcontractors", ["Subcontract", "Subcontractor", "Revised", "Certified (incl. VAT)",
                                           "Paid", "Retention held"],
                        [(s["number"], s["name"], Decimal(s["revised"]), Decimal(s["certified"]),
                          Decimal(s["paid"]), Decimal(s["retention"])) for s in f.get("subcontracts", [])], 2))
    defects = handover.defects.all()
    tables.append(T("Defects and outstanding items", ["Status", "Items"],
                    [(label, defects.filter(status=key).count()) for key, label in HandoverDefect_STATUS()]))
    tables.append(T("Handover documents", ["Item", "Required", "Provided", "Date"],
                    [(i.description, i.required, i.provided, i.provided_on) for i in handover.checklist.all()], 1))
    incidents = Incident.objects.filter(project=pr)
    tables.append(T("Safety and quality", ["Measure", "Value"], [
        ("Incidents recorded", incidents.count()),
        ("Serious injuries and fatalities", incidents.filter(category__in=Incident.SERIOUS).count()),
        ("Days lost to injury", sum(i.lost_days for i in incidents)),
        ("Non-conformance reports raised", NonConformance.objects.filter(project=pr).count()),
        ("Material tests failed", sum(1 for t in MaterialTest.objects.filter(project=pr) if t.outcome == "Failed")),
    ]))
    return doc(f"Final project report: {pr}", tables, handover.closing_notes)


def HandoverDefect_STATUS():
    from handover.models import HandoverDefect

    return HandoverDefect.STATUS