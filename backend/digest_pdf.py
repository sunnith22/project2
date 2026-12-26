"""
TIEI TPS Competency Portal — 2-Page Progress Digest PDF Generator
Page 1: TPS Basics (AE & TL) — 3 KPI Cards (Last Month Training Completed, Last Month Certified,
        Cumulative Training Completed till today) + Detail tables for KPI 1 & KPI 2.
Page 2: TPS Advance (GL, AM & DM) — Same 3 KPI Cards + Detail tables for KPI 1 & KPI 2,
        followed by Current Month Scheduled / Upcoming Training KPI Card.
"""

import io
import os
from datetime import datetime
from xml.sax.saxutils import escape as _esc

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (
    SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle, Image, PageBreak
)

NAVY = colors.HexColor("#123D65")
BLUE = colors.HexColor("#006BB6")
TEAL = colors.HexColor("#009D91")
ORANGE = colors.HexColor("#F58220")
EMERALD = colors.HexColor("#10B981")
SLATE_BG = colors.HexColor("#F8FAFC")
BORDER = colors.HexColor("#CBD5E1")
TEXT_DARK = colors.HexColor("#14243A")
TEXT_MUTED = colors.HexColor("#64748B")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_LOGO_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend", "static", "img", "tiei_logo.png"))


def _safe(v):
    return _esc(str(v if v is not None else ""))


def _build_kpi_row(cards, content_w):
    st_num = ParagraphStyle("KpiNum", fontName="Helvetica-Bold", fontSize=18, alignment=1, leading=21)
    st_lbl = ParagraphStyle("KpiLbl", fontName="Helvetica-Bold", fontSize=7.8, textColor=TEXT_MUTED, alignment=1, leading=10)
    st_sub = ParagraphStyle("KpiSub", fontName="Helvetica", fontSize=7, textColor=TEXT_MUTED, alignment=1, leading=9)

    col_w = content_w / len(cards)
    row_cells = []
    for val, lbl, sub, col in cards:
        cell = [
            Paragraph(f"<font color='{col.hexval()}'>{_safe(val)}</font>", st_num),
            Spacer(1, 1 * mm),
            Paragraph(_safe(lbl), st_lbl),
        ]
        if sub:
            cell.append(Paragraph(_safe(sub), st_sub))
        row_cells.append(cell)

    tbl = Table([row_cells], colWidths=[col_w] * len(cards))
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_BG),
        ("GRID", (0, 0), (-1, -1), 0.6, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
    ]))
    return tbl


def _build_detail_table(title, headers, rows_list, col_widths, header_color, empty_msg):
    st_sec = ParagraphStyle("Sec", fontName="Helvetica-Bold", fontSize=10, textColor=NAVY, spaceBefore=8, spaceAfter=4)
    st_th = ParagraphStyle("TH", fontName="Helvetica-Bold", fontSize=8, textColor=colors.white, leading=10)
    st_td = ParagraphStyle("TD", fontName="Helvetica", fontSize=7.8, textColor=TEXT_DARK, leading=10)
    st_td_bold = ParagraphStyle("TDB", fontName="Helvetica-Bold", fontSize=7.8, textColor=TEXT_DARK, leading=10)
    st_empty = ParagraphStyle("Emp", fontName="Helvetica-Oblique", fontSize=8, textColor=TEXT_MUTED, alignment=1, leading=11)

    elements = [Paragraph(_safe(title), st_sec)]
    data = [[Paragraph(_safe(h), st_th) for h in headers]]
    if rows_list:
        for row in rows_list:
            data.append([
                Paragraph(_safe(cell if cell not in (None, "") else "-"), st_td_bold if idx == 1 else st_td)
                for idx, cell in enumerate(row)
            ])
        tbl = Table(data, colWidths=col_widths, repeatRows=1)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), header_color),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, SLATE_BG]),
            ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 4),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
    else:
        data.append([Paragraph(_safe(empty_msg), st_empty)] + [Paragraph("", st_td)] * (len(headers) - 1))
        tbl = Table(data, colWidths=col_widths)
        tbl.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), header_color),
            ("SPAN", (0, 1), (-1, 1)),
            ("BACKGROUND", (0, 1), (-1, 1), colors.white),
            ("GRID", (0, 0), (-1, -1), 0.4, BORDER),
            ("TOPPADDING", (0, 1), (-1, 1), 8),
            ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
        ]))
    elements.append(tbl)
    return elements


def build_progress_digest_pdf_bytes(recipient, digest_meta, progress, logo_path=None):
    """
    Renders the 2-page PDF report:
      Page 1: TPS Basics (AE & TL)
      Page 2: TPS Advance (GL, AM & DM) + Upcoming Current-Month Training KPI Card
    """
    buf = io.BytesIO()
    content_w = A4[0] - 28 * mm
    period_label = digest_meta.get("period_label") or ""
    cadence_label = digest_meta.get("cadence_label") or "Monthly Competency Report"
    cur_month_label = progress.get("current_month_label") or datetime.now().strftime("%b %Y")
    r_name = (recipient.get("name") or "Manager").strip()
    r_role = (recipient.get("hierarchy_role") or "").strip()
    scope_txt = "All Eligible Associates (Plant-Wide)" if recipient.get("is_plant_wide") else "Your Reporting Team"

    st_hdr_title = ParagraphStyle("HdrTitle", fontName="Helvetica-Bold", fontSize=14, textColor=colors.white, leading=17)
    st_hdr_sub = ParagraphStyle("HdrSub", fontName="Helvetica", fontSize=8.8, textColor=colors.HexColor("#CBD5E1"), leading=11)
    st_track_bar = ParagraphStyle("TrackBar", fontName="Helvetica-Bold", fontSize=11, textColor=colors.white, leading=14)
    st_meta = ParagraphStyle("Meta", fontName="Helvetica", fontSize=8.2, textColor=TEXT_DARK, leading=11)

    def _footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(TEXT_MUTED)
        canvas.drawString(14 * mm, 9 * mm, f"Toyota Industries Engine India (TIEI)  •  TPS Competency Portal  •  {period_label}")
        canvas.drawRightString(A4[0] - 14 * mm, 9 * mm, f"Page {doc.page} of 2")
        canvas.restoreState()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=14 * mm,
        rightMargin=14 * mm,
        topMargin=12 * mm,
        bottomMargin=16 * mm,
    )
    story = []

    use_logo = logo_path or DEFAULT_LOGO_PATH
    logo_cell = (
        Image(use_logo, width=26 * mm, height=10 * mm, kind="proportional")
        if use_logo and os.path.exists(use_logo)
        else Paragraph("<b>TIEI</b>", st_hdr_title)
    )

    # ==========================================================
    # PAGE 1: TPS BASICS (AE & TL)
    # ==========================================================
    banner = Table(
        [[
            logo_cell,
            [
                Paragraph("TIEI TPS COMPETENCY PORTAL", st_hdr_title),
                Paragraph(f"{_safe(cadence_label)} — {_safe(period_label)}", st_hdr_sub),
            ],
        ]],
        colWidths=[32 * mm, content_w - 32 * mm],
    )
    banner.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), NAVY),
        ("BACKGROUND", (0, 0), (0, 0), colors.white),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("BOX", (0, 0), (-1, -1), 0.75, NAVY),
    ]))
    story.append(banner)
    story.append(Spacer(1, 3.5 * mm))

    meta_tbl = Table(
        [[
            Paragraph(f"<b>Prepared For:</b> {_safe(r_name)} ({_safe(r_role)}) &nbsp;|&nbsp; <b>Scope:</b> {_safe(scope_txt)}", st_meta),
            Paragraph(f"<b>Generated:</b> {datetime.now().strftime('%d %b %Y, %H:%M')}", st_meta),
        ]],
        colWidths=[content_w * 0.70, content_w * 0.30],
    )
    meta_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), SLATE_BG),
        ("BOX", (0, 0), (-1, -1), 0.5, BORDER),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(meta_tbl)
    story.append(Spacer(1, 4 * mm))

    # TPS Basics Track Strip
    b_hdr = Table([[Paragraph("TPS BASICS — AE &amp; TL EMPLOYEES", st_track_bar)]], colWidths=[content_w])
    b_hdr.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), TEAL),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(b_hdr)
    story.append(Spacer(1, 3 * mm))

    basics = progress["basics"]
    story.append(_build_kpi_row([
        (len(basics["training_completed"]), f"Training Completed", period_label, BLUE),
        (len(basics["certified"]), "Certified", period_label, EMERALD),
        (basics["cumulative_trained"], "Total Training Completed", "Cumulative till today", TEAL),
    ], content_w))
    story.append(Spacer(1, 3 * mm))

    story.extend(_build_detail_table(
        f"1) TPS Basics — Training Completed in {period_label} ({len(basics['training_completed'])})",
        ["Emp ID", "Associate Name", "Department", "Batch", "Completed"],
        [[f"#{x['emp_no']}", x["name"], x["working_area"], x["batch_name"], x["end_date"]] for x in basics["training_completed"]],
        [18 * mm, 46 * mm, 46 * mm, 50 * mm, 22 * mm],
        BLUE,
        f"No TPS Basics training completions recorded in {period_label}.",
    ))

    story.extend(_build_detail_table(
        f"2) TPS Basics — Certified in {period_label} ({len(basics['certified'])})",
        ["Emp ID", "Associate Name", "Department", "Level", "Cert No", "Issue Date"],
        [[f"#{x['emp_no']}", x["name"], x["working_area"], x["level_name"], x["cert_no"], x["issue_date"]] for x in basics["certified"]],
        [18 * mm, 42 * mm, 40 * mm, 32 * mm, 28 * mm, 22 * mm],
        TEAL,
        f"No TPS Basics certifications issued in {period_label}.",
    ))

    # ==========================================================
    # PAGE 2: TPS ADVANCE (GL, AM & DM) + UPCOMING CURRENT MONTH
    # ==========================================================
    story.append(PageBreak())

    a_hdr = Table(
        [[
            Paragraph("TPS ADVANCE — GL, AM &amp; DM EMPLOYEES", st_track_bar),
            Paragraph(f"<font size='8.5'>{_safe(period_label)}</font>", ParagraphStyle("Rt", fontName="Helvetica-Bold", fontSize=8.5, textColor=colors.white, alignment=2)),
        ]],
        colWidths=[content_w * 0.72, content_w * 0.28],
    )
    a_hdr.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), ORANGE),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))
    story.append(a_hdr)
    story.append(Spacer(1, 3.5 * mm))

    adv = progress["advance"]
    story.append(_build_kpi_row([
        (len(adv["training_completed"]), "Training Completed", period_label, BLUE),
        (len(adv["certified"]), "Certified", period_label, EMERALD),
        (adv["cumulative_trained"], "Total Training Completed", "Cumulative till today", ORANGE),
    ], content_w))
    story.append(Spacer(1, 3 * mm))

    story.extend(_build_detail_table(
        f"1) TPS Advance — Training Completed in {period_label} ({len(adv['training_completed'])})",
        ["Emp ID", "Associate Name", "Department", "Batch", "Completed"],
        [[f"#{x['emp_no']}", x["name"], x["working_area"], x["batch_name"], x["end_date"]] for x in adv["training_completed"]],
        [18 * mm, 46 * mm, 46 * mm, 50 * mm, 22 * mm],
        BLUE,
        f"No TPS Advance training completions recorded in {period_label}.",
    ))

    story.extend(_build_detail_table(
        f"2) TPS Advance — Certified in {period_label} ({len(adv['certified'])})",
        ["Emp ID", "Associate Name", "Department", "Level", "Cert No", "Issue Date"],
        [[f"#{x['emp_no']}", x["name"], x["working_area"], x["level_name"], x["cert_no"], x["issue_date"]] for x in adv["certified"]],
        [18 * mm, 42 * mm, 40 * mm, 32 * mm, 28 * mm, 22 * mm],
        ORANGE,
        f"No TPS Advance certifications issued in {period_label}.",
    ))

    # Bottom Highlight KPI Card: Current Month Scheduled / Upcoming Training
    story.append(Spacer(1, 8 * mm))
    up = progress["upcoming"]
    st_up_title = ParagraphStyle("UpTitle", fontName="Helvetica-Bold", fontSize=10, textColor=NAVY, leading=13)
    st_up_num = ParagraphStyle("UpNum", fontName="Helvetica-Bold", fontSize=24, textColor=NAVY, alignment=1, leading=28)
    st_up_sub = ParagraphStyle("UpSub", fontName="Helvetica", fontSize=8.5, textColor=TEXT_MUTED, leading=12)

    batch_summary_lines = ""
    if up["batches"]:
        batch_summary_lines = "<br/>".join(
            f"&bull; <b>{_safe(b['batch_name'])}</b> ({_safe(b['category'])}) — {_safe(b['start_date'])} &nbsp;[{b['count']} trainee(s)]"
            for b in up["batches"][:6]
        )
    else:
        batch_summary_lines = f"No upcoming training batches scheduled for {_safe(cur_month_label)}."

    up_card = Table(
        [[
            [
                Paragraph(f"<font color='{NAVY.hexval()}'>{up['total']}</font>", st_up_num),
                Paragraph(f"<b>Trainees</b>", ParagraphStyle("Uc", fontName="Helvetica-Bold", fontSize=8, textColor=BLUE, alignment=1)),
            ],
            [
                Paragraph(f"Scheduled Training — Current Month ({_safe(cur_month_label)})", st_up_title),
                Spacer(1, 1.5 * mm),
                Paragraph(
                    f"<b>TPS Basics:</b> {up['basics_count']} &nbsp;&nbsp;|&nbsp;&nbsp; <b>TPS Advance:</b> {up['advance_count']}",
                    ParagraphStyle("UpBr", fontName="Helvetica", fontSize=9, textColor=TEXT_DARK, leading=12),
                ),
                Spacer(1, 1.5 * mm),
                Paragraph(batch_summary_lines, st_up_sub),
            ],
        ]],
        colWidths=[38 * mm, content_w - 38 * mm],
    )
    up_card.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EBF3FB")),
        ("BOX", (0, 0), (-1, -1), 1.0, BLUE),
        ("LINEAFTER", (0, 0), (0, -1), 0.75, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 10),
    ]))
    story.append(up_card)

    doc.build(story, onFirstPage=_footer, onLaterPages=_footer)
    buf.seek(0)
    return buf.getvalue()
