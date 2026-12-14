from datetime import date
from decimal import Decimal

from django.core.management.base import BaseCommand

from hr.models import PayeBand, StatutoryRuleSet


class Command(BaseCommand):
    help = "Create the Kenyan statutory rate set as at February 2026 (unverified)."

    def handle(self, *args, **options):
        rule, created = StatutoryRuleSet.objects.get_or_create(
            effective_from=date(2026, 2, 1),
            defaults=dict(
                name="Kenya statutory rates (NSSF year 4, PAYE bands of Finance Act 2023)",
                personal_relief=Decimal("2400"),
                nssf_lower_limit=Decimal("9000"),
                nssf_upper_limit=Decimal("108000"),
                notes=(
                    "Seeded in December 2026. Check against KRA, NSSF and SHA"
                    "Authority publications before verifying. PAYE changes were still before "
                    "Parliament: add a new rate set when they become law."
                ),
            ),
        )
        if created:
            for lower, rate in [(0, 10), (24000, 25), (32333, 30), (500000, "32.5"), (800000, 35)]:
                PayeBand.objects.create(rule_set=rule, lower_bound=Decimal(lower), rate=Decimal(str(rate)))
            self.stdout.write("Created the rate set (not yet verified).")
        else:
            self.stdout.write("The rate set already exists.")