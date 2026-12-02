from django.contrib.auth.models import Group, Permission
from django.core.management.base import BaseCommand

# Add to this list as we build each module.
ROLE_PERMISSIONS = {
    "Managing Director": [
        "projects.view_project", "projects.change_project",
        "projects.view_projectmember",
        "clients.view_client",
        "accounts.view_user",
    ],
    "Project Manager": [
        "projects.view_project", "projects.add_project", "projects.change_project",
        "projects.view_projectmember", "projects.add_projectmember",
        "projects.change_projectmember", "projects.delete_projectmember",
        "clients.view_client",
        "accounts.view_user",
    ],
}


class Command(BaseCommand):
    help = "Assign permissions to the standard roles (safe to repeat)."

    def handle(self, *args, **options):
        for group_name, codes in ROLE_PERMISSIONS.items():
            group = Group.objects.get(name=group_name)
            perms = []
            for code in codes:
                app_label, codename = code.split(".")
                perms.append(
                    Permission.objects.get(
                        content_type__app_label=app_label, codename=codename
                    )
                )
            group.permissions.set(perms)
            self.stdout.write(f"{group_name}: {len(perms)} permissions set")