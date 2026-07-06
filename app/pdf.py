"""Generate a Segmic-letterhead PDF for a customer quotation."""
import io
from datetime import datetime, timedelta
from reportlab.lib.pagesizes import A4
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image
)

BRAND_GREEN = colors.HexColor("#2E7D32")
LIGHT_GREEN = colors.HexColor("#E8F5E9")


def render_quotation_pdf(quote_number: str, rfq_number: str, customer_name: str | None,
                         customer_email: str | None, quote: dict) -> bytes:
    """quote = QuoteCompute as dict (from pricing.to_dict)."""
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4,
                            leftMargin=15 * mm, rightMargin=15 * mm,
                            topMargin=15 * mm, bottomMargin=15 * mm)
    styles = getSampleStyleSheet()
    h = ParagraphStyle("h", parent=styles["Heading1"], textColor=BRAND_GREEN, fontSize=20)
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8, leading=10)
    normal = styles["Normal"]
    story = []

    # Header
    story.append(Paragraph("<b>SEGMIC ENGINEERING TRADING FZE</b>", h))
    story.append(Paragraph(
        "SIT Tower, Office #1114, Dubai Silicon Oasis, Dubai, UAE<br/>"
        "Phone: +971 4 339 0576 &nbsp;&nbsp; Email: info@segmic.com &nbsp;&nbsp; Web: www.segmic.com<br/>"
        "P.O Box: 342014 &nbsp;&nbsp; License No: 14996",
        small,
    ))
    story.append(Spacer(1, 6 * mm))

    today = datetime.utcnow().date()
    valid_until = today + timedelta(days=15)
    meta = [
        ["Quotation No.", quote_number, "Date", today.isoformat()],
        ["RFQ No.", rfq_number, "Valid Until", valid_until.isoformat()],
        ["Customer", customer_name or "—", "Email", customer_email or "—"],
    ]
    tbl = Table(meta, colWidths=[30 * mm, 70 * mm, 25 * mm, 50 * mm])
    tbl.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (0, -1), LIGHT_GREEN),
        ("BACKGROUND", (2, 0), (2, -1), LIGHT_GREEN),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.append(tbl)
    story.append(Spacer(1, 6 * mm))

    # Items table
    header = ["#", "Part No.", "Brand", "Qty", "Unit (AED)", "Total (AED)"]
    rows = [header]
    for i, line in enumerate(quote.get("items", []), 1):
        rows.append([
            str(i),
            line.get("model", ""),
            line.get("brand", "") or "",
            str(line.get("qty", "")),
            f"{line.get('unit_sell_aed', 0):,.2f}",
            f"{line.get('line_total_aed', 0):,.2f}",
        ])
    items_tbl = Table(rows, colWidths=[10 * mm, 70 * mm, 25 * mm, 15 * mm, 30 * mm, 30 * mm], repeatRows=1)
    items_tbl.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (-1, 0), BRAND_GREEN),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (3, 1), (-1, -1), "RIGHT"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.whitesmoke, colors.white]),
    ]))
    story.append(items_tbl)
    story.append(Spacer(1, 4 * mm))

    # Totals
    totals = [["Subtotal", f"{quote.get('subtotal_aed', 0):,.2f} AED"]]
    if quote.get("discount_amount_aed"):
        totals.append([f"Discount ({quote['discount_pct']}%)", f"-{quote['discount_amount_aed']:,.2f} AED"])
    totals.append([f"Shipping ({quote.get('shipping_explanation','')})", f"{quote.get('shipping_amount_aed',0):,.2f} AED"])
    if quote.get("emergency_fee_aed"):
        totals.append(["Emergency handling", f"{quote['emergency_fee_aed']:,.2f} AED"])
    totals.append([f"VAT ({quote.get('vat_rate_pct',0)}%)", f"{quote.get('vat_amount_aed',0):,.2f} AED"])
    totals.append(["Grand Total", f"{quote.get('grand_total_aed',0):,.2f} AED"])

    tot_tbl = Table(totals, colWidths=[120 * mm, 60 * mm])
    tot_tbl.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, -1), "Helvetica", 9),
        ("ALIGN", (1, 0), (1, -1), "RIGHT"),
        ("BACKGROUND", (0, -1), (-1, -1), BRAND_GREEN),
        ("TEXTCOLOR", (0, -1), (-1, -1), colors.white),
        ("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 10),
        ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
    ]))
    story.append(tot_tbl)
    story.append(Spacer(1, 6 * mm))

    story.append(Paragraph("<b>Terms &amp; Conditions</b>", normal))
    story.append(Paragraph(
        "• Validity: 15 days from quotation date.<br/>"
        "• Delivery: as per supplier lead time stated.<br/>"
        "• Warranty: 12 months unless otherwise specified.<br/>"
        "• Payment: 100% advance unless agreed otherwise.<br/>"
        "• Prices in AED inclusive of margin and listed shipping.<br/>",
        small,
    ))
    story.append(Spacer(1, 6 * mm))
    story.append(Paragraph("For Segmic Engineering Trading FZE<br/><br/>"
                           "_______________________<br/>Authorized Signatory", normal))

    doc.build(story)
    return buf.getvalue()
