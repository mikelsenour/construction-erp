from django.core.management.base import BaseCommand

from workflow.models import MessageTemplate

BODY = "Hello {user},\n\n{title}\n{message}\n\nOpen it here: {link}\n\nConstruction ERP"


class Command(BaseCommand):
    help = "Create the starting message templates (safe to repeat)."

    def handle(self, *args, **options):
        for code in ("default", "task", "overdue", "safety"):
            MessageTemplate.objects.get_or_create(
                code=code, defaults={"subject": "[ERP] {title}", "body": BODY}
            )
        self.stdout.write("Message templates ready.")