from decimal import ROUND_HALF_UP, Decimal

from django.db import transaction
from django.utils import timezone

from .models import StockBalance, StockMovement, Store

INCREASE = {"opening", "receipt", "return", "transfer_in", "adjustment_in"}
DECREASE = {"issue", "transfer_out", "adjustment_out"}


class StockError(Exception):
    pass


def post_movement(
    *, store, material, movement_type, quantity, user,
    unit_cost=None, movement_date=None, project=None,
    document_type="", document_number="", remarks="", opening=False,
):
    """Record one stock movement and update the balance, safely."""
    quantity = Decimal(quantity)
    if quantity <= 0:
        raise StockError("Quantity must be above zero.")
    if movement_type not in INCREASE | DECREASE:
        raise StockError("Unknown movement type.")
    if opening and movement_type == "adjustment_in":
        movement_type = "opening"

    with transaction.atomic():
        # Lock the store so postings to it happen one at a time
        Store.objects.select_for_update().get(pk=store.pk)
        balance, _ = StockBalance.objects.get_or_create(store=store, material=material)
        balance = StockBalance.objects.select_for_update().get(pk=balance.pk)

        if movement_type in INCREASE:
            cost = balance.average_cost if unit_cost is None else Decimal(unit_cost)
            if cost < 0:
                raise StockError("The unit cost cannot be negative.")
            new_quantity = balance.quantity + quantity
            total_value = balance.quantity * balance.average_cost + quantity * cost
            balance.average_cost = (total_value / new_quantity).quantize(
                Decimal("0.0001"), rounding=ROUND_HALF_UP
            )
            balance.quantity = new_quantity
            signed = quantity
        else:
            if quantity > balance.quantity:
                raise StockError(
                    f"Not enough stock of {material.name} in {store.name}: "
                    f"available {balance.quantity:,.3f}, needed {quantity:,.3f}."
                )
            cost = balance.average_cost
            balance.quantity -= quantity
            signed = -quantity

        balance.save()
        return StockMovement.objects.create(
            store=store,
            material=material,
            movement_type=movement_type,
            quantity=signed,
            unit_cost=cost,
            movement_date=movement_date or timezone.localdate(),
            project=project,
            document_type=document_type,
            document_number=document_number,
            remarks=remarks,
            created_by=user,
        )