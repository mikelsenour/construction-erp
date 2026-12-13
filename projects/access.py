from django.db.models import Q

from .models import Project

# Roles that can see every project. Finance will probably need to be added later.
SEE_ALL_GROUPS = {
    "Managing Director", "Accountant / Finance Officer",
    "Health and Safety Officer", "Quality Control Officer",
}


def projects_for_user(user):
    """The projects this user is allowed to see."""
    if user.is_superuser or user.groups.filter(name__in=SEE_ALL_GROUPS).exists():
        return Project.objects.all()
    return Project.objects.filter(
        Q(project_manager=user) | Q(members__user=user) | Q(created_by=user)
    ).distinct()