from django.core.management.base import BaseCommand

from workflow.alerts import run_alerts


class Command(BaseCommand):
    help = "Run the alert checks and create notifications."

    def handle(self, *args, **options):
        created, errors = run_alerts()
        self.stdout.write(f"{created} new notification(s).")
        for error in errors:
            self.stdout.write(f"Problem: {error}")