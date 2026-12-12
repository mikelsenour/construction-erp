from django.core.management.base import BaseCommand

from catalogue.models import MaterialCategory, Unit

UNITS = [
    ("nr", "Number"), ("pc", "Piece"), ("m", "Metre"), ("m2", "Square metre"),
    ("m3", "Cubic metre"), ("kg", "Kilogram"), ("t", "Tonne"), ("ltr", "Litre"),
    ("bag", "Bag"), ("sht", "Sheet"), ("rl", "Roll"), ("len", "Length"),
    ("bdl", "Bundle"), ("pr", "Pair"), ("trip", "Trip"), ("day", "Day"),
    ("hr", "Hour"), ("sum", "Lump sum"),
]

CATEGORIES = [
    "Cement and concrete", "Aggregates and sand", "Steel and reinforcement",
    "Blocks and bricks", "Timber", "Roofing", "Plumbing", "Electrical",
    "Paints and finishes", "Tiles and flooring", "Doors and windows",
    "Hardware and fixings", "Fuel and lubricants", "Safety and PPE","First aid and medical supplies", "Other",
]


class Command(BaseCommand):
    help = "Create the starting units and material categories (safe to repeat)."

    def handle(self, *args, **options):
        MaterialCategory.objects.filter(
            name__in=["Safety and PPE", "First aid and medical supplies"]
        ).update(is_safety=True)
        for code, name in UNITS:
            Unit.objects.get_or_create(code=code, defaults={"name": name})
        for name in CATEGORIES:
            MaterialCategory.objects.get_or_create(name=name)
        self.stdout.write(f"Units: {Unit.objects.count()}, categories: {MaterialCategory.objects.count()}")