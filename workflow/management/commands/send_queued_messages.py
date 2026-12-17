from django.core.management.base import BaseCommand

from workflow.notify import send_queued


class Command(BaseCommand):
    help = "Send queued emails and SMS messages (safe to run when offline: failures are retried)."

    def handle(self, *args, **options):
        sent, failed = send_queued()
        self.stdout.write(f"Sent {sent}, failed {failed}.")