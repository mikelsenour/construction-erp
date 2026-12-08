from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone
from django.core.validators import MinValueValidator
from requisitions.models import Requisition, RequisitionLine

from catalogue.models import Material
from core.models import ApprovableModel, ApprovalError, AuditedModel
from core.numbering import next_document_number
from projects.models import Project
from procurement.models import POLine, PurchaseOrder


class Store(AuditedModel):
    TYPES = [("central", "Central store"), ("site", "Site store")]

    code = models.CharField(max_length=10, unique=True)
    name = models.CharField(max_length=100)
    store_type = models.CharField(max_length=10, choices=TYPES, default="central")
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="stores"
    )
    location = models.CharField(max_length=200, blank=True)
    storekeeper = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True,
        on_delete=models.PROTECT, related_name="stores_kept",
    )
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def clean(self):
        if self.store_type == "site" and not self.project_id:
            raise ValidationError({"project": "A site store must be linked to a project."})

    def __str__(self):
        return f"{self.code} - {self.name}"


class StockBalance(models.Model):
    """Current quantity and average cost. Changed only by inventory.services."""

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="balances")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="balances")
    quantity = models.DecimalField(max_digits=16, decimal_places=3, default=0)
    average_cost = models.DecimalField(max_digits=14, decimal_places=4, default=0)

    class Meta:
        unique_together = ("store", "material")
        ordering = ["store", "material"]

    @property
    def value(self):
        return (self.quantity * self.average_cost).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.material.name} in {self.store.code}: {self.quantity}"


class StockMovement(models.Model):
    """The stock ledger. Rows are never changed or deleted."""

    TYPES = [
        ("opening", "Opening stock"),
        ("receipt", "Receipt"),
        ("return", "Return to store"),
        ("transfer_in", "Transfer in"),
        ("transfer_out", "Transfer out"),
        ("issue", "Issue"),
        ("adjustment_in", "Adjustment (increase)"),
        ("adjustment_out", "Adjustment (decrease)"),
    ]

    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="movements")
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="movements")
    movement_type = models.CharField(max_length=20, choices=TYPES)
    quantity = models.DecimalField(
        max_digits=16, decimal_places=3, help_text="Positive adds stock, negative removes it."
    )
    unit_cost = models.DecimalField(max_digits=14, decimal_places=4)
    movement_date = models.DateField(default=timezone.localdate)
    project = models.ForeignKey(
        Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    document_type = models.CharField(max_length=30, blank=True)
    document_number = models.CharField(max_length=40, blank=True)
    remarks = models.CharField(max_length=200, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError(
                "Stock movements cannot be changed. Post a correcting adjustment instead."
            )
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("Stock movements cannot be deleted.")

    @property
    def value(self):
        return (self.quantity * self.unit_cost).quantize(Decimal("0.01"))

    def __str__(self):
        return f"{self.get_movement_type_display()} {self.quantity} x {self.material.name}"


class StockAdjustment(ApprovableModel):
    REASONS = [
        ("opening_stock", "Opening stock"),
        ("damaged", "Damaged"),
        ("lost", "Lost or stolen"),
        ("expired", "Expired"),
        ("count_correction", "Stock count correction"),
        ("other", "Other"),
    ]
    STATUS = [
        ("draft", "Draft"),
        ("submitted", "Submitted for approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]
    approval_permission = "inventory.approve_stockadjustment"

    adjustment_number = models.CharField(max_length=30, unique=True, editable=False)
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="adjustments")
    adjustment_date = models.DateField(default=timezone.localdate)
    reason = models.CharField(max_length=20, choices=REASONS)
    remarks = models.TextField("Explanation", blank=True)
    supporting_document = models.FileField(upload_to="adjustments/", blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("approve_stockadjustment", "Can approve and reject stock adjustments"),
        ]

    @property
    def is_editable(self):
        return self.status in ("draft", "rejected")

    def save(self, *args, **kwargs):
        if not self.adjustment_number:
            self.adjustment_number = next_document_number("ADJ")
        super().save(*args, **kwargs)

    def approve(self, user, comment=""):
        from django.db import transaction

        from .services import StockError, post_movement

        with transaction.atomic():
            super().approve(user, comment)
            for line in self.lines.select_related("material"):
                increase = line.quantity_change > 0
                try:
                    post_movement(
                        store=self.store,
                        material=line.material,
                        movement_type="adjustment_in" if increase else "adjustment_out",
                        quantity=abs(line.quantity_change),
                        unit_cost=line.unit_cost if increase else None,
                        movement_date=self.adjustment_date,
                        document_type="ADJ",
                        document_number=self.adjustment_number,
                        remarks=self.get_reason_display(),
                        user=user,
                        opening=self.reason == "opening_stock",
                    )
                except StockError as exc:
                    raise ApprovalError(str(exc))

    def __str__(self):
        return f"{self.adjustment_number} - {self.store.code}"


class AdjustmentLine(AuditedModel):
    adjustment = models.ForeignKey(
        StockAdjustment, on_delete=models.CASCADE, related_name="lines"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity_change = models.DecimalField(
        max_digits=14, decimal_places=3,
        help_text="Use a minus sign to reduce stock.",
    )
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, null=True, blank=True,
        help_text="Cost per unit for stock being added.",
    )

    class Meta:
        unique_together = ("adjustment", "material")

    def clean(self):
        errors = {}
        if self.quantity_change == 0:
            errors["quantity_change"] = "The quantity change cannot be zero."
        if self.material_id and not self.material.is_active:
            errors["material"] = "This material is no longer active."
        if self.quantity_change and self.quantity_change > 0:
            reason = getattr(self.adjustment, "reason", "") if self.adjustment_id else ""
            if reason == "opening_stock" and self.unit_cost is None:
                errors["unit_cost"] = "Opening stock needs a unit cost."
        if self.unit_cost is not None and self.unit_cost < 0:
            errors["unit_cost"] = "The unit cost cannot be negative."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.material.name} {self.quantity_change}"
class IssueError(Exception):
    pass


class MaterialIssue(AuditedModel):
    STATUS = [("draft", "Draft"), ("issued", "Issued")]

    issue_number = models.CharField(max_length=30, unique=True, editable=False)
    requisition = models.ForeignKey(
        Requisition, on_delete=models.PROTECT, related_name="issues"
    )
    store = models.ForeignKey(Store, on_delete=models.PROTECT, related_name="issues")
    issue_date = models.DateField(default=timezone.localdate)
    recipient_name = models.CharField("Received by", max_length=150)
    remarks = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    issued_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    issued_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Material issue note"
        permissions = [("post_materialissue", "Can post (issue) material issue notes")]

    @property
    def is_editable(self):
        return self.status == "draft"

    @property
    def total_cost(self):
        return sum((line.amount for line in self.lines.all()), Decimal("0"))

    def clean(self):
        errors = {}
        if self.status == "draft":
            if self.requisition_id and self.requisition.status not in (
                "approved", "partially_fulfilled",
            ):
                errors["requisition"] = "Only an approved requisition can be issued against."
            if self.store_id and not self.store.is_active:
                errors["store"] = "This store is not active."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.issue_number:
            self.issue_number = next_document_number("MIN")
        super().save(*args, **kwargs)

    def post(self, user):
        """Issue the materials: reduce stock and record costs. All or nothing."""
        from .services import StockError, post_movement

        with transaction.atomic():
            issue = MaterialIssue.objects.select_for_update().get(pk=self.pk)
            if issue.status != "draft":
                raise IssueError("This issue note has already been issued.")
            requisition = Requisition.objects.select_for_update().get(
                pk=issue.requisition_id
            )
            if requisition.status not in ("approved", "partially_fulfilled"):
                raise IssueError("The requisition is not open for issuing.")
            lines = list(issue.lines.all())
            if not lines:
                raise IssueError("Add at least one line before issuing.")

            for line in lines:
                req_line = RequisitionLine.objects.select_for_update().get(
                    pk=line.requisition_line_id
                )
                name = req_line.material.name
                if req_line.requisition_id != requisition.pk:
                    raise IssueError(
                        f"{name} is not on requisition {requisition.requisition_number}."
                    )
                remaining = req_line.quantity - req_line.fulfilled_quantity
                if line.quantity > remaining:
                    raise IssueError(
                        f"{name}: only {remaining:,.3f} is still to be issued "
                        f"on this requisition."
                    )
                try:
                    movement = post_movement(
                        store=issue.store,
                        material=req_line.material,
                        movement_type="issue",
                        quantity=line.quantity,
                        user=user,
                        project=requisition.project,
                        movement_date=issue.issue_date,
                        document_type="MIN",
                        document_number=issue.issue_number,
                        remarks=f"Issued to {issue.recipient_name}",
                    )
                except StockError as exc:
                    raise IssueError(str(exc))

                line.unit_cost = movement.unit_cost
                line.updated_by = user
                line.save(update_fields=["unit_cost", "updated_by", "updated_at"])
                req_line.fulfilled_quantity += line.quantity
                req_line.updated_by = user
                req_line.save(
                    update_fields=["fulfilled_quantity", "updated_by", "updated_at"]
                )

            issue.status = "issued"
            issue.issued_by = user
            issue.issued_at = timezone.now()
            issue.updated_by = user
            issue.save()
            requisition.refresh_fulfilment_status(user)

    def __str__(self):
        return f"{self.issue_number} - {self.requisition.requisition_number}"


class MaterialIssueLine(AuditedModel):
    issue = models.ForeignKey(
        MaterialIssue, on_delete=models.CASCADE, related_name="lines"
    )
    requisition_line = models.ForeignKey(
        RequisitionLine, on_delete=models.PROTECT, related_name="issue_lines"
    )
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit_cost = models.DecimalField(
        "Cost per unit at issue", max_digits=14, decimal_places=4,
        default=0, editable=False,
    )

    class Meta:
        unique_together = ("issue", "requisition_line")

    @property
    def material(self):
        return self.requisition_line.material

    @property
    def amount(self):
        return (self.quantity * self.unit_cost).quantize(Decimal("0.01"))

    def clean(self):
        if self.issue_id and self.requisition_line_id:
            if self.requisition_line.requisition_id != self.issue.requisition_id:
                raise ValidationError(
                    {"requisition_line": "This line is not on the issue note's requisition."}
                )

    def __str__(self):
        return f"{self.requisition_line.material.name} x {self.quantity}"
class TransferError(Exception):
    pass


class ReturnError(Exception):
    pass


class StoreTransfer(AuditedModel):
    STATUS = [
        ("draft", "Draft"),
        ("in_transit", "In transit"),
        ("received", "Received"),
    ]

    transfer_number = models.CharField(max_length=30, unique=True, editable=False)
    from_store = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="transfers_out"
    )
    to_store = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="transfers_in"
    )
    transfer_date = models.DateField(default=timezone.localdate)
    remarks = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=12, choices=STATUS, default="draft")
    dispatched_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    dispatched_at = models.DateTimeField(null=True, blank=True, editable=False)
    received_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    received_at = models.DateTimeField(null=True, blank=True, editable=False)
    receipt_remarks = models.CharField(
        max_length=200, blank=True,
        help_text="Required if less arrived than was sent.",
    )

    class Meta:
        ordering = ["-created_at"]
        permissions = [
            ("dispatch_storetransfer", "Can dispatch store transfers"),
            ("receive_storetransfer", "Can receive store transfers"),
        ]

    def clean(self):
        errors = {}
        if self.from_store_id and self.to_store_id:
            if self.from_store_id == self.to_store_id:
                errors["to_store"] = "The two stores must be different."
        if self.status == "draft":
            if self.from_store_id and not self.from_store.is_active:
                errors["from_store"] = "This store is not active."
            if self.to_store_id and not self.to_store.is_active:
                errors["to_store"] = "This store is not active."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        if not self.transfer_number:
            self.transfer_number = next_document_number("TRF")
        super().save(*args, **kwargs)

    @property
    def shortage_quantity(self):
        if self.status != "received":
            return Decimal("0")
        return sum(
            (line.quantity - (line.received_quantity or 0) for line in self.lines.all()),
            Decimal("0"),
        )

    def dispatch(self, user):
        from .services import StockError, post_movement

        with transaction.atomic():
            transfer = StoreTransfer.objects.select_for_update().get(pk=self.pk)
            if transfer.status != "draft":
                raise TransferError("This transfer has already been dispatched.")
            lines = list(transfer.lines.select_related("material"))
            if not lines:
                raise TransferError("Add at least one line before dispatching.")
            for line in lines:
                try:
                    movement = post_movement(
                        store=transfer.from_store,
                        material=line.material,
                        movement_type="transfer_out",
                        quantity=line.quantity,
                        user=user,
                        movement_date=transfer.transfer_date,
                        document_type="TRF",
                        document_number=transfer.transfer_number,
                        remarks=f"To {transfer.to_store.code}",
                    )
                except StockError as exc:
                    raise TransferError(str(exc))
                line.unit_cost = movement.unit_cost
                line.updated_by = user
                line.save(update_fields=["unit_cost", "updated_by", "updated_at"])
            transfer.status = "in_transit"
            transfer.dispatched_by = user
            transfer.dispatched_at = timezone.now()
            transfer.updated_by = user
            transfer.save()

    def receive(self, user):
        from .services import StockError, post_movement

        with transaction.atomic():
            transfer = StoreTransfer.objects.select_for_update().get(pk=self.pk)
            if transfer.status != "in_transit":
                raise TransferError("Only a transfer that is in transit can be received.")
            lines = list(transfer.lines.select_related("material"))
            short = False
            for line in lines:
                name = line.material.name
                if line.received_quantity is None:
                    raise TransferError(
                        f"Enter the received quantity for {name} (0 if none arrived)."
                    )
                if line.received_quantity < 0 or line.received_quantity > line.quantity:
                    raise TransferError(
                        f"{name}: the received quantity must be between 0 and {line.quantity:,.3f}."
                    )
                if line.received_quantity < line.quantity:
                    short = True
            if short and not transfer.receipt_remarks.strip():
                raise TransferError(
                    "Some items arrived short. Please explain in the receipt remarks."
                )
            for line in lines:
                if line.received_quantity > 0:
                    try:
                        post_movement(
                            store=transfer.to_store,
                            material=line.material,
                            movement_type="transfer_in",
                            quantity=line.received_quantity,
                            unit_cost=line.unit_cost,
                            user=user,
                            movement_date=timezone.localdate(),
                            document_type="TRF",
                            document_number=transfer.transfer_number,
                            remarks=f"From {transfer.from_store.code}",
                        )
                    except StockError as exc:
                        raise TransferError(str(exc))
            transfer.status = "received"
            transfer.received_by = user
            transfer.received_at = timezone.now()
            transfer.updated_by = user
            transfer.save()

    def __str__(self):
        return f"{self.transfer_number} ({self.from_store.code} to {self.to_store.code})"


class TransferLine(AuditedModel):
    transfer = models.ForeignKey(
        StoreTransfer, on_delete=models.CASCADE, related_name="lines"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(
        "Quantity sent", max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    received_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, null=True, blank=True,
    )
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, default=0, editable=False
    )

    class Meta:
        unique_together = ("transfer", "material")

    def clean(self):
        if self.material_id and not self.material.is_active:
            raise ValidationError({"material": "This material is no longer active."})

    def __str__(self):
        return f"{self.material.name} x {self.quantity}"


class MaterialReturn(AuditedModel):
    STATUS = [("draft", "Draft"), ("posted", "Posted")]

    return_number = models.CharField(max_length=30, unique=True, editable=False)
    project = models.ForeignKey(
        Project, on_delete=models.PROTECT, related_name="material_returns"
    )
    store = models.ForeignKey(
        Store, on_delete=models.PROTECT, related_name="returns",
        verbose_name="Return to store",
    )
    return_date = models.DateField(default=timezone.localdate)
    returned_by_name = models.CharField("Returned by", max_length=150)
    remarks = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    posted_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("post_materialreturn", "Can post material returns")]

    @property
    def is_editable(self):
        return self.status == "draft"

    def clean(self):
        if self.status == "draft" and self.store_id and not self.store.is_active:
            raise ValidationError({"store": "This store is not active."})

    def save(self, *args, **kwargs):
        if not self.return_number:
            self.return_number = next_document_number("RTN")
        super().save(*args, **kwargs)

    def post(self, user):
        from .services import StockError, post_movement

        with transaction.atomic():
            ret = MaterialReturn.objects.select_for_update().get(pk=self.pk)
            if ret.status != "draft":
                raise ReturnError("This return has already been posted.")
            Project.objects.select_for_update().get(pk=ret.project_id)
            lines = list(ret.lines.select_related("material"))
            if not lines:
                raise ReturnError("Add at least one line before posting.")

            for line in lines:
                name = line.material.name
                history = StockMovement.objects.filter(
                    project=ret.project, material=line.material,
                    movement_type__in=("issue", "return"),
                )
                net_issued = -sum((m.quantity for m in history), Decimal("0"))
                if line.quantity > net_issued:
                    raise ReturnError(
                        f"{name}: only {max(net_issued, Decimal('0')):,.3f} has been "
                        f"issued to this project and not yet returned."
                    )
                issues = [m for m in history if m.movement_type == "issue"]
                issued_qty = -sum((m.quantity for m in issues), Decimal("0"))
                issued_value = -sum((m.quantity * m.unit_cost for m in issues), Decimal("0"))
                cost = (issued_value / issued_qty).quantize(Decimal("0.0001"))
                try:
                    post_movement(
                        store=ret.store,
                        material=line.material,
                        movement_type="return",
                        quantity=line.quantity,
                        unit_cost=cost,
                        user=user,
                        project=ret.project,
                        movement_date=ret.return_date,
                        document_type="RTN",
                        document_number=ret.return_number,
                        remarks=f"Returned by {ret.returned_by_name}",
                    )
                except StockError as exc:
                    raise ReturnError(str(exc))
                line.unit_cost = cost
                line.updated_by = user
                line.save(update_fields=["unit_cost", "updated_by", "updated_at"])

            ret.status = "posted"
            ret.posted_by = user
            ret.posted_at = timezone.now()
            ret.updated_by = user
            ret.save()

    def __str__(self):
        return f"{self.return_number} - {self.project.project_number}"


class ReturnLine(AuditedModel):
    material_return = models.ForeignKey(
        MaterialReturn, on_delete=models.CASCADE, related_name="lines"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(
        max_digits=14, decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit_cost = models.DecimalField(
        "Credit per unit", max_digits=14, decimal_places=4,
        default=0, editable=False,
    )

    class Meta:
        unique_together = ("material_return", "material")

    def clean(self):
        if self.material_id and not self.material.is_active:
            raise ValidationError({"material": "This material is no longer active."})

    def __str__(self):
        return f"{self.material.name} x {self.quantity}"
REJECTION_REASONS = [
    ("damaged", "Damaged"),
    ("defective", "Defective"),
    ("wrong_item", "Wrong item"),
    ("below_spec", "Below specification"),
    ("excess", "Excess quantity"),
    ("other", "Other"),
]

OPEN_ORDER_STATUSES = ("issued", "acknowledged", "partially_delivered")


class GRNError(Exception):
    pass


class GoodsReceivedNote(AuditedModel):
    STATUS = [("draft", "Draft"), ("posted", "Posted")]

    grn_number = models.CharField(max_length=30, unique=True, editable=False)
    purchase_order = models.ForeignKey(
        PurchaseOrder, on_delete=models.PROTECT, related_name="grns"
    )
    store = models.ForeignKey(
        Store, null=True, blank=True, on_delete=models.PROTECT, related_name="grns",
        help_text="Leave blank to use the order's delivery store.",
    )
    received_date = models.DateField(default=timezone.localdate)
    delivery_note_number = models.CharField(
        "Supplier's delivery note number", max_length=50, blank=True
    )
    supplier_invoice_number = models.CharField(max_length=50, blank=True)
    inspection_done = models.BooleanField(
        "The delivered items have been inspected", default=False
    )
    remarks = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    posted_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "Goods received note"
        permissions = [("post_goodsreceivednote", "Can post goods received notes")]

    @property
    def is_editable(self):
        return self.status == "draft"

    def clean(self):
        errors = {}
        if self.status == "draft" and self.purchase_order_id:
            po = self.purchase_order
            if self._state.adding and po.status not in OPEN_ORDER_STATUSES:
                errors["purchase_order"] = "This order is not open for receiving goods."
            store = self.store if self.store_id else po.delivery_store
            if store is None:
                errors["store"] = "Choose a store: the order has no delivery store."
            elif not store.is_active:
                errors["store"] = "This store is not active."
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        adding = self._state.adding
        if not self.grn_number:
            self.grn_number = next_document_number("GRN")
        if not self.store_id and self.purchase_order_id:
            self.store = self.purchase_order.delivery_store
        super().save(*args, **kwargs)
        if adding:
            for po_line in self.purchase_order.lines.select_related("material"):
                if po_line.quantity - po_line.received_quantity > 0:
                    GRNLine.objects.get_or_create(
                        grn=self, po_line=po_line,
                        defaults={
                            "created_by": self.created_by,
                            "updated_by": self.updated_by,
                        },
                    )

    def post(self, user):
        """Receive the delivery into stock. All or nothing."""
        from .services import StockError, post_movement

        with transaction.atomic():
            grn = GoodsReceivedNote.objects.select_for_update().get(pk=self.pk)
            if grn.status != "draft":
                raise GRNError("This note has already been posted.")
            po = PurchaseOrder.objects.select_for_update().get(pk=grn.purchase_order_id)
            if po.status not in OPEN_ORDER_STATUSES:
                raise GRNError("The order is not open for receiving goods.")
            if not grn.inspection_done:
                raise GRNError("Confirm that the delivered items were inspected.")
            if not grn.delivery_note_number.strip():
                raise GRNError("Enter the supplier's delivery note number.")
            store = grn.store or po.delivery_store
            if store is None or not store.is_active:
                raise GRNError("There is no active store to receive into.")
            lines = list(grn.lines.all())
            if not any(l.delivered_quantity > 0 for l in lines):
                raise GRNError("No delivered quantities have been entered.")

            for line in lines:
                if line.delivered_quantity == 0 and line.accepted_quantity == 0:
                    continue
                po_line = POLine.objects.select_for_update().select_related(
                    "material"
                ).get(pk=line.po_line_id)
                name = po_line.material.name
                accepted = line.accepted_quantity
                rejected = line.delivered_quantity - accepted
                if rejected < 0:
                    raise GRNError(f"{name}: accepted is more than delivered.")
                if rejected > 0 and not line.rejection_reason:
                    raise GRNError(f"{name}: give a reason for the rejected quantity.")
                outstanding = po_line.quantity - po_line.received_quantity
                if accepted > outstanding:
                    raise GRNError(
                        f"{name}: only {outstanding:,.3f} is still due on the order. "
                        f"Reject the excess."
                    )
                if accepted > 0:
                    try:
                        post_movement(
                            store=store,
                            material=po_line.material,
                            movement_type="receipt",
                            quantity=accepted,
                            unit_cost=po_line.unit_price,
                            user=user,
                            movement_date=grn.received_date,
                            document_type="GRN",
                            document_number=grn.grn_number,
                            remarks=f"From {po.supplier.name}",
                        )
                    except StockError as exc:
                        raise GRNError(str(exc))
                    po_line.received_quantity += accepted
                    po_line.updated_by = user
                    po_line.save(
                        update_fields=["received_quantity", "updated_by", "updated_at"]
                    )
                    material = po_line.material
                    material.latest_purchase_rate = po_line.unit_price
                    material.updated_by = user
                    material.save(
                        update_fields=["latest_purchase_rate", "updated_by", "updated_at"]
                    )
                line.unit_cost = po_line.unit_price
                line.updated_by = user
                line.save(update_fields=["unit_cost", "updated_by", "updated_at"])
                if rejected > 0:
                    SupplierClaim.objects.create(
                        supplier=po.supplier, grn=grn, material=po_line.material,
                        quantity=rejected, reason=line.rejection_reason,
                        notes=line.notes, created_by=user, updated_by=user,
                    )

            order_lines = list(po.lines.all())
            if all(l.received_quantity >= l.quantity for l in order_lines):
                new_status = "completed"
            elif any(l.received_quantity > 0 for l in order_lines):
                new_status = "partially_delivered"
            else:
                new_status = po.status
            if new_status != po.status:
                po.status = new_status
                po.updated_by = user
                po.save()

            grn.status = "posted"
            grn.posted_by = user
            grn.posted_at = timezone.now()
            grn.updated_by = user
            grn.save()

    def __str__(self):
        return f"{self.grn_number} - {self.purchase_order.po_number}"


class GRNLine(AuditedModel):
    grn = models.ForeignKey(
        GoodsReceivedNote, on_delete=models.CASCADE, related_name="lines"
    )
    po_line = models.ForeignKey(POLine, on_delete=models.PROTECT, related_name="grn_lines")
    delivered_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, validators=[MinValueValidator(0)]
    )
    accepted_quantity = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, validators=[MinValueValidator(0)]
    )
    rejection_reason = models.CharField(
        max_length=12, choices=REJECTION_REASONS, blank=True
    )
    notes = models.CharField(max_length=200, blank=True)
    unit_cost = models.DecimalField(
        max_digits=14, decimal_places=4, default=0, editable=False
    )

    class Meta:
        unique_together = ("grn", "po_line")

    @property
    def rejected_quantity(self):
        return self.delivered_quantity - self.accepted_quantity

    def clean(self):
        errors = {}
        if self.accepted_quantity > self.delivered_quantity:
            errors["accepted_quantity"] = "Accepted cannot be more than delivered."
        elif self.rejected_quantity > 0 and not self.rejection_reason:
            errors["rejection_reason"] = "Give a reason for the rejected quantity."
        if errors:
            raise ValidationError(errors)

    def __str__(self):
        return f"{self.po_line.material.name}: {self.accepted_quantity} accepted"


class SupplierClaim(AuditedModel):
    STATUS = [("open", "Open"), ("resolved", "Resolved")]

    supplier = models.ForeignKey(
        "suppliers.Supplier", on_delete=models.PROTECT, related_name="claims"
    )
    grn = models.ForeignKey(
        GoodsReceivedNote, on_delete=models.PROTECT, related_name="claims"
    )
    material = models.ForeignKey(Material, on_delete=models.PROTECT, related_name="+")
    quantity = models.DecimalField(max_digits=14, decimal_places=3)
    reason = models.CharField(max_length=12, choices=REJECTION_REASONS)
    notes = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=10, choices=STATUS, default="open")
    resolution = models.TextField(
        blank=True, help_text="What was agreed: replacement, credit note, refund..."
    )
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, editable=False,
        on_delete=models.PROTECT, related_name="+",
    )
    resolved_at = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta:
        ordering = ["-created_at"]

    def clean(self):
        if self.status == "resolved" and not self.resolution.strip():
            raise ValidationError({"resolution": "Record how the claim was resolved."})

    def __str__(self):
        return f"{self.supplier.name}: {self.quantity} x {self.material.name}"