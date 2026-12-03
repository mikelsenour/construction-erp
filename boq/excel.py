from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from io import BytesIO

from django.db import transaction
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from .models import BOQItem, BOQSection

HEADERS = [
    "Section No", "Section Title", "Item No", "Description",
    "Unit", "Quantity", "Rate", "Provisional (Yes/No)", "Amount",
]
REQUIRED_COLUMNS = 8
MAX_ERRORS = 25


class BOQImportError(Exception):
    def __init__(self, errors):
        super().__init__("; ".join(errors))
        self.errors = errors


# ---------------------------------------------------------------- export
def export_workbook(boq):
    wb = Workbook()
    ws = wb.active
    ws.title = "BOQ"
    ws.append(HEADERS)
    for cell in ws[1]:
        cell.font = Font(bold=True)

    row = 2
    for section in boq.sections.all():
        for item in section.items.all():
            ws.append([
                section.number, section.title, item.item_number,
                item.description, item.unit,
                float(item.quantity), float(item.rate),
                "Yes" if item.is_provisional else "No",
                f"=F{row}*G{row}",
            ])
            row += 1

    # Keep section and item numbers as text so Excel does not turn 1.10 into 1.1
    for r in range(2, row + 500):
        ws.cell(row=r, column=1).number_format = "@"
        ws.cell(row=r, column=3).number_format = "@"

    for column, width in zip("ABCDEFGHI", (12, 28, 10, 55, 8, 12, 14, 12, 16)):
        ws.column_dimensions[column].width = width

    summary = wb.create_sheet("Summary")
    summary.append(["BOQ", str(boq)])
    summary.append(["Title", boq.title])
    for label, value in [
        ("Measured work", boq.measured_total),
        ("Provisional sums", boq.provisional_total),
        ("Subtotal", boq.subtotal),
        ("Less discount", boq.discount_amount),
        ("Add contingency", boq.contingency_amount),
        ("Total before VAT", boq.total_before_vat),
        ("VAT", boq.vat_amount),
        ("GRAND TOTAL", boq.grand_total),
    ]:
        summary.append([label, float(value)])
    summary.column_dimensions["A"].width = 22
    summary.column_dimensions["B"].width = 30

    buffer = BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


# ---------------------------------------------------------------- import
def _text(value):
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _number(value, places, max_abs, label, row, errors):
    if value is None or str(value).strip() == "":
        errors.append(f"Row {row}: {label} is required.")
        return None
    try:
        number = Decimal(str(value).replace(",", "").strip())
    except InvalidOperation:
        errors.append(f"Row {row}: {label} '{value}' is not a number.")
        return None
    if not number.is_finite() or number < 0:
        errors.append(f"Row {row}: {label} must be zero or more.")
        return None
    number = number.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    if number >= max_abs:
        errors.append(f"Row {row}: {label} is too large.")
        return None
    return number


def _provisional(value, row, errors):
    text = _text(value).lower()
    if text in ("yes", "y", "true", "1"):
        return True
    if text in ("", "no", "n", "false", "0"):
        return False
    errors.append(f"Row {row}: Provisional must be Yes or No.")
    return False


def import_workbook(boq, uploaded_file, user):
    """Read the spreadsheet, check every row, then create sections and items.
    Returns (number of sections, number of items)."""
    try:
        wb = load_workbook(uploaded_file, read_only=True, data_only=True)
        raw_rows = list(wb.worksheets[0].iter_rows(values_only=True))
        wb.close()
    except Exception:
        raise BOQImportError(
            ["The file could not be read. Please upload a valid .xlsx Excel file."]
        )

    if not raw_rows:
        raise BOQImportError(["The file is empty."])

    header = [_text(v).lower() for v in list(raw_rows[0])[:REQUIRED_COLUMNS]]
    expected = [h.lower() for h in HEADERS[:REQUIRED_COLUMNS]]
    if header != expected:
        raise BOQImportError([
            "The first row does not match the expected column headings. "
            "Download a BOQ as Excel and keep its layout."
        ])

    errors, sections, items = [], {}, []

    for number, raw in enumerate(raw_rows[1:], start=2):
        cells = (list(raw) + [None] * REQUIRED_COLUMNS)[:REQUIRED_COLUMNS]
        if all(_text(c) == "" for c in cells):
            continue  # blank row

        sec_no, sec_title, item_no, desc, unit, qty, rate, prov = cells
        sec_no, sec_title = _text(sec_no), _text(sec_title)
        item_no, desc, unit = _text(item_no), _text(desc), _text(unit)

        if not sec_no:
            errors.append(f"Row {number}: Section No is required.")
        elif len(sec_no) > 10:
            errors.append(f"Row {number}: Section No is longer than 10 characters.")
        elif sec_no not in sections:
            if not sec_title:
                errors.append(
                    f"Row {number}: Section Title is required for section {sec_no}."
                )
            else:
                sections[sec_no] = sec_title[:200]

        if not item_no:
            errors.append(f"Row {number}: Item No is required.")
        elif len(item_no) > 20:
            errors.append(f"Row {number}: Item No is longer than 20 characters.")
        if not desc:
            errors.append(f"Row {number}: Description is required.")
        if not unit:
            errors.append(f"Row {number}: Unit is required.")
        elif len(unit) > 20:
            errors.append(f"Row {number}: Unit is longer than 20 characters.")

        items.append({
            "section": sec_no,
            "item_number": item_no,
            "description": desc,
            "unit": unit,
            "quantity": _number(qty, 3, Decimal(10) ** 11, "Quantity", number, errors),
            "rate": _number(rate, 2, Decimal(10) ** 12, "Rate", number, errors),
            "is_provisional": _provisional(prov, number, errors),
        })

    if not items and not errors:
        errors.append("No items were found in the file.")
    if errors:
        extra = len(errors) - MAX_ERRORS
        shown = errors[:MAX_ERRORS]
        if extra > 0:
            shown.append(f"...and {extra} more problems.")
        raise BOQImportError(shown)

    with transaction.atomic():
        created = {}
        for order, (sec_no, sec_title) in enumerate(sections.items(), start=1):
            created[sec_no] = BOQSection.objects.create(
                boq=boq, number=sec_no, title=sec_title,
                sort_order=order * 10, created_by=user, updated_by=user,
            )
        for order, item in enumerate(items, start=1):
            BOQItem.objects.create(
                section=created[item["section"]],
                item_number=item["item_number"],
                description=item["description"],
                unit=item["unit"],
                quantity=item["quantity"],
                rate=item["rate"],
                is_provisional=item["is_provisional"],
                sort_order=order * 10,
                created_by=user,
                updated_by=user,
            )
    return len(sections), len(items)