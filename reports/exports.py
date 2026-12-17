import io
import re
from xml.sax.saxutils import escape

from django.utils import timezone

NUMBER = re.compile(r"^-?[\d,]*\.?\d+$")


def _value(text, numeric):
    if numeric and isinstance(text, str) and NUMBER.match(text):
        try:
            return float(text.replace(",", ""))
        except ValueError:
            return text
    return text


def export_xlsx(data, filters_text, company):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([company.name if company else "Construction ERP"])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([data["title"]])
    ws["A2"].font = Font(bold=True, size=12)
    if filters_text:
        ws.append([filters_text])
    ws.append([f"Generated {timezone.localtime():%d %b %Y %H:%M}"])
    if data.get("note"):
        ws.append([data["note"]])
    ws.append([])
    widths = {}
    for t in data["tables"]:
        if t["title"]:
            ws.append([t["title"]])
            ws.cell(row=ws.max_row, column=1).font = Font(bold=True)
        ws.append(t["columns"])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
        for i, name in enumerate(t["columns"], start=1):
            widths[i] = max(widths.get(i, 0), len(str(name)))
        for r in t["rows"]:
            values = [_value(v, i >= t["text_cols"]) for i, v in enumerate(r["cells"])]
            ws.append(values)
            for i, c in enumerate(ws[ws.max_row], start=1):
                widths[i] = max(widths.get(i, 0), len(str(c.value or "")))
                if r["bold"]:
                    c.font = Font(bold=True)
                if isinstance(c.value, float):
                    c.number_format = "#,##0.00"
                    c.alignment = Alignment(horizontal="right")
        ws.append([])
    for index, width in widths.items():
        ws.column_dimensions[get_column_letter(index)].width = min(width + 2, 60)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def export_pdf(data, filters_text, company):
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    wide = any(len(t["columns"]) > 6 for t in data["tables"])
    size = landscape(A4) if wide else A4
    usable = size[0] - 30 * mm
    buffer = io.BytesIO()
    pdf = SimpleDocTemplate(
        buffer, pagesize=size, leftMargin=15 * mm, rightMargin=15 * mm,
        topMargin=14 * mm, bottomMargin=16 * mm, title=data["title"],
    )
    base = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=base["BodyText"], fontSize=8, leading=10)
    right = ParagraphStyle("right", parent=small, alignment=TA_RIGHT)
    story = []

    name = company.name if company else "Construction ERP"
    lines = [f"<b><font size=13>{escape(name)}</font></b>"]
    if company:
        for part in (company.physical_address, company.phone, company.email, company.kra_pin):
            if part:
                lines.append(escape(str(part).replace("\n", ", ")))
    head = [Paragraph("<br/>".join(lines), small)]
    try:
        if company and company.logo:
            head.insert(0, Image(company.logo.path, width=20 * mm, height=20 * mm, kind="proportional"))
    except Exception:
        pass
    header = Table([head], colWidths=[22 * mm, usable - 22 * mm] if len(head) == 2 else [usable])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [header, Spacer(1, 4 * mm), Paragraph(f"<b><font size=12>{escape(data['title'])}</font></b>", base["BodyText"])]
    if filters_text:
        story.append(Paragraph(escape(filters_text), small))
    story.append(Paragraph(f"Generated {timezone.localtime():%d %b %Y %H:%M}", small))
    if data.get("note"):
        story.append(Paragraph(f"<i>{escape(data['note'])}</i>", small))
    story.append(Spacer(1, 3 * mm))

    for t in data["tables"]:
        if t["title"]:
            story.append(Paragraph(f"<b>{escape(t['title'])}</b>", base["BodyText"]))
        count = len(t["columns"])
        text_cols = t["text_cols"]
        weights = [3 if i < text_cols else 1.5 for i in range(count)]
        widths = [usable * w / sum(weights) for w in weights]
        rows = [[Paragraph(f"<b>{escape(str(c))}</b>", small if i < text_cols else right)
                 for i, c in enumerate(t["columns"])]]
        for r in t["rows"]:
            rows.append([
                Paragraph(f"<b>{escape(str(v))}</b>" if r["bold"] else escape(str(v)),
                          small if i < text_cols else right)
                for i, v in enumerate(r["cells"])
            ])
        if len(rows) == 1:
            rows.append([Paragraph("Nothing to show.", small)] + [""] * (count - 1))
        table = Table(rows, colWidths=widths, repeatRows=1)
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8e8e8")),
            ("LINEBELOW", (0, 0), (-1, -1), 0.25, colors.HexColor("#bbbbbb")),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story += [table, Spacer(1, 5 * mm)]

    def footer(canvas, document):
        canvas.setFont("Helvetica", 7)
        canvas.drawString(15 * mm, 8 * mm, f"{name} - {data['title']}")
        canvas.drawRightString(size[0] - 15 * mm, 8 * mm, f"Page {document.page}")

    pdf.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()