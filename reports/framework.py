from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

from django.utils import timezone

REGISTRY = {}
GROUPS = [
    "Project", "Financial", "Procurement and inventory",
    "Workforce and equipment", "Quality and safety",
]


@dataclass
class ReportDef:
    slug: str
    title: str
    group: str
    permission: str
    params: tuple
    func: object
    description: str = ""


def report(slug, title, group, permission, params=(), description=""):
    def decorator(func):
        REGISTRY[slug] = ReportDef(slug, title, group, permission, tuple(params), func, description)
        return func
    return decorator


@dataclass
class Params:
    user: object
    start: date
    end: date
    as_at: date
    project: object = None
    account: object = None


def cell(value):
    if value is None:
        return ""
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (Decimal, float)):
        return f"{value:,.2f}"
    if isinstance(value, datetime):
        return timezone.localtime(value).strftime("%d %b %Y %H:%M")
    if isinstance(value, date):
        return f"{value:%d %b %Y}"
    return str(value)


def T(title, columns, rows, text=1, bold_last=False):
    """A table. The first `text` columns are text, the rest are numbers or dates."""
    out = [{"cells": [cell(v) for v in r], "bold": False} for r in rows]
    if bold_last and out:
        out[-1]["bold"] = True
    return {"title": title, "columns": columns, "rows": out, "text_cols": text}


def doc(title, tables, note=""):
    return {"title": title, "note": note, "tables": tables}


def need_project(title):
    return doc(title, [], "Choose a project above.")