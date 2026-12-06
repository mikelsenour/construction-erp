from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db.models import Sum

from inventory.models import StockBalance, StockMovement


class Command(BaseCommand):
    help = "Check that every stock balance equals the sum of its ledger movements."

    def handle(self, *args, **options):
        problems = 0
        for balance in StockBalance.objects.select_related("store", "material"):
            total = StockMovement.objects.filter(
                store=balance.store, material=balance.material
            ).aggregate(t=Sum("quantity"))["t"] or Decimal("0")
            if total != balance.quantity:
                problems += 1
                self.stdout.write(
                    f"MISMATCH {balance.store.code} / {balance.material.name}: "
                    f"balance {balance.quantity}, ledger {total}"
                )
        if problems:
            self.stdout.write(f"{problems} problem(s) found.")
        else:
            self.stdout.write("All stock balances match the ledger.")