from projects.access import projects_for_user

from .models import Requisition

# Roles that work across projects and need to see every requisition
SEE_ALL_GROUPS = {"Managing Director", "Procurement Officer", "Storekeeper"}


def requisitions_for_user(user):
    if user.is_superuser or user.groups.filter(name__in=SEE_ALL_GROUPS).exists():
        return Requisition.objects.all()
    allowed = projects_for_user(user).values("pk")
    return Requisition.objects.filter(project__in=allowed)