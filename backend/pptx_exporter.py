"""
Zero-dependency OOXML PowerPoint (.pptx) exporter for TIEI TPS Action Learning Presentation Boards.
Standard TIEI Layout (matched to user-approved reference deck):
  - Electric Blue (#0000FF) -> Cyan (#00E5FF) gradient top accent bar across all 7 slides
  - Clean white header strip with bold navy (#0B2E59) titles ABOVE the bar (zero overlap)
  - Embedded TIEI India logo top-right + X/7 pagination bottom-right on every slide
  - Slide 1: Elevated white card, large blue T/P/S initials, Post Learning Assignment, Presented by
  - Slide 2: Larger crisp Training Details & Classroom Summary + light yellow (#FFFFCC) Program Focus
  - Slide 3: Phase-1 & Phase-2 Action Learning Flow diagram
  - Slides 4-6: 'SL no' column + dynamic auto-sized table row heights based on wrapped content
  - Slide 6: 3.6 Own Outlook populated + 7. Own Outlook After Jishuken-2 kept present & BLANK
  - Slide 7: Master Trainer Evaluation & emerald 3.9 Overall Performance banner
  - Complete Office 365 OOXML package parts (zero PowerPoint repair prompt)
"""

from datetime import datetime
import io
import math
import os
import re
import zipfile
from xml.sax.saxutils import escape as _xml_escape

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend", "static", "img", "tiei_logo.png"))

W_IN = 13.333333
H_IN = 7.5
INCH = 914400
W_EMU = 12192000  # Exact 16:9 widescreen (13.333333 in)
H_EMU = 6858000   # Exact 7.5 in

# TIEI Standard Palette
T_BG = "F4F7FA"
T_CARD = "FFFFFF"
T_SOFT = "EBF3FB"
T_YELLOW = "FFFFCC"
T_BORDER = "CBD5E1"
T_BAR_L = "0000FF"
T_BAR_R = "00E5FF"
T_TITLE = "0B2E59"
T_NAVY = "002060"
T_DARK_GREEN = "003300"
T_ACCENT = "006BB6"
T_ACCENT2 = "0891B2"
T_BODY = "14243A"
T_MUTED = "64748B"
T_BAD = "DC2626"
T_BAD_BG = "FEF2F2"
T_GOOD = "059669"
T_GOOD_BG = "ECFDF5"
T_GANTT = "006BB6"

WEEKS = [
    ("N1W3", "N+1\nW3"),
    ("N1W4", "N+1\nW4"),
    ("N2W1", "N+2\nW1"),
    ("N2W2", "N+2\nW2"),
    ("N2W3", "N+2\nW3"),
    ("N2W4", "N+2\nW4"),
    ("N3W1", "N+3\nW1"),
    ("N3W2", "N+3\nW2"),
    ("N3W3", "N+3\nW3"),
    ("N3W4", "N+3\nW4"),
]


def _x(val):
    return _xml_escape(str(val or ""), {'"': "&quot;", "'": "&apos;"})


def _emu(inches):
    return int(round(inches * INCH))


def _clean_presenter_name(assoc, emp_name=""):
    """Extracts a clean presenter name for the cover slide (e.g., 'NAGALING KAMMAR')."""
    if emp_name and str(emp_name).strip():
        return str(emp_name).strip().upper()
    raw = str(assoc or "").strip()
    raw = re.sub(r"\s*\(#[^)]*\).*$", "", raw).strip()
    raw = re.sub(r"\s*[—–-]\s*(AE|TL|GL|AM|DM|WT|MANAGER|TRAINER).*$", "", raw, flags=re.IGNORECASE).strip()
    return raw.upper() if raw else "ASSOCIATE"


def _rect(sp_id, x, y, w, h, fill_hex=None, line_hex=None, line_pt=0.75, radius=None):
    prst = "roundRect" if radius else "rect"
    adj = f'<a:avLst><a:gd name="adj" fmla="val {radius}"/></a:avLst>' if radius else "<a:avLst/>"
    fill = f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>' if fill_hex else "<a:noFill/>"
    ln = (
        f'<a:ln w="{int(line_pt * 12700)}"><a:solidFill><a:srgbClr val="{line_hex}"/></a:solidFill></a:ln>'
        if line_hex else "<a:ln><a:noFill/></a:ln>"
    )
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="R{sp_id}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{adj}</a:prstGeom>{fill}{ln}</p:spPr>'
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
    )


def _grad_bar(sp_id, x, y, w, h, c_left=T_BAR_L, c_right=T_BAR_R):
    """Smooth electric blue -> cyan horizontal accent bar."""
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="GBar{sp_id}"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        '<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        '<a:gradFill rotWithShape="1"><a:gsLst>'
        f'<a:gs pos="0"><a:srgbClr val="{c_left}"/></a:gs>'
        f'<a:gs pos="100000"><a:srgbClr val="{c_right}"/></a:gs>'
        '</a:gsLst><a:lin ang="0" scaled="1"/></a:gradFill>'
        '<a:ln><a:noFill/></a:ln></p:spPr>'
        '<p:txBody><a:bodyPr/><a:lstStyle/><a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
    )


def _pic(sp_id, r_id, x, y, w, h):
    return (
        f'<p:pic><p:nvPicPr><p:cNvPr id="{sp_id}" name="Logo{sp_id}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
    )


def _textbox(sp_id, x, y, w, h, lines, fill_hex=None, border_hex=None, border_pt=0.75,
             align="l", anchor="t", pad_lr=0.14, pad_tb=0.08, radius=None):
    prst = "roundRect" if radius else "rect"
    adj = f'<a:avLst><a:gd name="adj" fmla="val {radius}"/></a:avLst>' if radius else "<a:avLst/>"
    fill = f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>' if fill_hex else "<a:noFill/>"
    ln = (
        f'<a:ln w="{int(border_pt * 12700)}"><a:solidFill><a:srgbClr val="{border_hex}"/></a:solidFill></a:ln>'
        if border_hex else "<a:ln><a:noFill/></a:ln>"
    )
    paras = []
    for item in lines:
        if isinstance(item, tuple):
            txt = item[0]
            pt = item[1] if len(item) > 1 else 14
            bold = item[2] if len(item) > 2 else False
            color = item[3] if len(item) > 3 else T_BODY
            p_align = item[4] if len(item) > 4 else align
            space_after = item[5] if len(item) > 5 else 2
        else:
            txt, pt, bold, color, p_align, space_after = str(item), 14, False, T_BODY, align, 2
        b_attr = ' b="1"' if bold else ' b="0"'
        sz = int(round(pt * 100))
        sub_lines = str(txt or "").split("\n")
        if not sub_lines:
            sub_lines = [""]
        for sub in sub_lines:
            if sub == "":
                paras.append(f'<a:p><a:pPr algn="{p_align}"><a:spcAft><a:spcPts val="{int(space_after * 100)}"/></a:spcAft></a:pPr><a:endParaRPr lang="en-US" sz="{sz}"/></a:p>')
            else:
                paras.append(
                    f'<a:p><a:pPr algn="{p_align}"><a:spcAft><a:spcPts val="{int(space_after * 100)}"/></a:spcAft></a:pPr>'
                    f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                    f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                    f'<a:latin typeface="Calibri"/></a:rPr>'
                    f'<a:t>{_x(sub)}</a:t></a:r></a:p>'
                )
    if not paras:
        paras.append('<a:p><a:endParaRPr lang="en-US" sz="1400"/></a:p>')
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="TB{sp_id}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{adj}</a:prstGeom>{fill}{ln}</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="{_emu(pad_lr)}" rIns="{_emu(pad_lr)}" tIns="{_emu(pad_tb)}" bIns="{_emu(pad_tb)}"/>'
        f'<a:lstStyle/>{"".join(paras)}</p:txBody></p:sp>'
    )


def _rich_textbox(sp_id, x, y, w, h, rich_paras, fill_hex=None, border_hex=None,
                  border_pt=0.75, anchor="ctr", pad_lr=0.14, pad_tb=0.08, radius=None):
    """rich_paras: list of (align, space_after_pt, [(text, pt, bold, color), ...])"""
    prst = "roundRect" if radius else "rect"
    adj = f'<a:avLst><a:gd name="adj" fmla="val {radius}"/></a:avLst>' if radius else "<a:avLst/>"
    fill = f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>' if fill_hex else "<a:noFill/>"
    ln = (
        f'<a:ln w="{int(border_pt * 12700)}"><a:solidFill><a:srgbClr val="{border_hex}"/></a:solidFill></a:ln>'
        if border_hex else "<a:ln><a:noFill/></a:ln>"
    )
    paras = []
    for p_align, spc_after, runs in rich_paras:
        r_xml = []
        for text, pt, bold, color in runs:
            b_attr = ' b="1"' if bold else ' b="0"'
            sz = int(round(pt * 100))
            r_xml.append(
                f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/></a:rPr>'
                f'<a:t>{_x(text)}</a:t></a:r>'
            )
        paras.append(
            f'<a:p><a:pPr algn="{p_align}"><a:spcAft><a:spcPts val="{int(spc_after * 100)}"/></a:spcAft></a:pPr>'
            f'{"".join(r_xml)}</a:p>'
        )
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="RTB{sp_id}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{adj}</a:prstGeom>{fill}{ln}</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="{_emu(pad_lr)}" rIns="{_emu(pad_lr)}" tIns="{_emu(pad_tb)}" bIns="{_emu(pad_tb)}"/>'
        f'<a:lstStyle/>{"".join(paras)}</p:txBody></p:sp>'
    )


def _estimate_wrapped_lines(text, col_w_in, font_pt, pad_in=0.14, bold=False):
    """Estimates wrapped visual line count inside a table cell for dynamic row sizing."""
    s = str(text or "").strip()
    if not s:
        return 1
    usable_w = max(0.28, col_w_in - pad_in)
    # Calibri average char width in inches (~0.0072*pt normal, slightly wider bold/caps)
    factor = 0.0078 if bold else 0.0071
    chars_per_line = max(3, int(usable_w / (font_pt * factor)))
    total_lines = 0
    for para in s.split("\n"):
        p = para.strip()
        if not p:
            total_lines += 1
            continue
        words = p.split()
        cur_len = 0
        p_lines = 1
        for w in words:
            wl = len(w)
            if cur_len == 0:
                if wl > chars_per_line:
                    p_lines += (wl - 1) // chars_per_line
                    cur_len = wl % chars_per_line or chars_per_line
                else:
                    cur_len = wl
            elif cur_len + 1 + wl <= chars_per_line:
                cur_len += 1 + wl
            else:
                p_lines += 1
                if wl > chars_per_line:
                    p_lines += (wl - 1) // chars_per_line
                    cur_len = wl % chars_per_line or chars_per_line
                else:
                    cur_len = wl
        total_lines += p_lines
    return max(1, total_lines)


def _cell_text(cell_val):
    return cell_val[0] if isinstance(cell_val, tuple) else str(cell_val or "")


def _auto_table_layout(rows_data, col_widths_in, header_rows=1, font_candidates=(16, 14.5, 13, 12, 11, 10, 9),
                       max_total_h=5.65, hdr_bonus=1.0, min_data_h=0.44, min_hdr_h=0.58):
    """Picks the largest readable font size & exact row heights so the table auto-fits content."""
    best = None
    for f_pt in font_candidates:
        h_pt = min(17.0, f_pt + hdr_bonus)
        row_hs = []
        for r_idx, row in enumerate(rows_data):
            is_hdr = r_idx < header_rows
            pt = h_pt if is_hdr else f_pt
            max_lines = 1
            for c_idx, cw in enumerate(col_widths_in):
                txt = _cell_text(row[c_idx]) if c_idx < len(row) else ""
                # Narrow week columns hold concise strings like 'N+1\nW3'
                pad_in = 0.06 if cw < 0.65 else 0.14
                ln = _estimate_wrapped_lines(txt, cw, pt, pad_in=pad_in, bold=is_hdr)
                if ln > max_lines:
                    max_lines = ln
            line_h = (pt * 1.28) / 72.0
            pad_v = 0.18 if is_hdr else 0.16
            rh = max(min_hdr_h if is_hdr else min_data_h, max_lines * line_h + pad_v)
            row_hs.append(round(rh, 3))
        total_h = sum(row_hs)
        best = (f_pt, h_pt, row_hs, total_h)
        if total_h <= max_total_h:
            return best
    # Fallback: scale heights proportionally so table strictly never overflows slide bottom
    f_pt, h_pt, row_hs, total_h = best
    if total_h > max_total_h and total_h > 0:
        scale = max_total_h / total_h
        row_hs = [max(0.28, round(rh * scale, 3)) for rh in row_hs]
        total_h = sum(row_hs)
    return f_pt, h_pt, row_hs, total_h


def _auto_font_pt(text, box_w_in, box_h_in, candidates=(22, 20, 18, 16, 14, 12.5, 11, 10), pad_lr=0.2, pad_tb=0.2):
    """Picks largest font size that fits multi-line text inside a card box without clipping."""
    usable_h = max(0.3, box_h_in - 2 * pad_tb)
    for pt in candidates:
        ln = _estimate_wrapped_lines(text, box_w_in, pt, pad_in=2 * pad_lr)
        need_h = ln * ((pt * 1.32) / 72.0)
        if need_h <= usable_h:
            return pt
    return candidates[-1]


def _table_shape(sp_id, x, y, w, col_widths_in, rows_data, header_rows=1, row_heights_in=None,
                 font_pt=14, hdr_pt=14, max_total_h=5.65):
    if row_heights_in is None:
        font_pt, hdr_pt, row_heights_in, _ = _auto_table_layout(
            rows_data, col_widths_in, header_rows=header_rows, max_total_h=max_total_h
        )
    total_h = sum(row_heights_in)
    grid_cols = "".join(f'<a:gridCol w="{_emu(cw)}"/>' for cw in col_widths_in)

    tr_xml = []
    for r_idx, row in enumerate(rows_data):
        is_hdr = r_idx < header_rows
        rh_emu = _emu(row_heights_in[r_idx])
        cells = []
        for c_idx in range(len(col_widths_in)):
            cell_val = row[c_idx] if c_idx < len(row) else ""
            if isinstance(cell_val, tuple):
                txt = cell_val[0]
                fill_c = cell_val[1]
                txt_c = cell_val[2]
                bold_c = cell_val[3]
                algn = cell_val[4] if len(cell_val) > 4 else "ctr"
            else:
                txt = str(cell_val or "")
                fill_c = T_ACCENT if is_hdr else (T_CARD if r_idx % 2 == 1 else "F8FAFC")
                txt_c = "FFFFFF" if is_hdr else T_BODY
                bold_c = is_hdr
                algn = "ctr" if is_hdr else "l"
            b_attr = ' b="1"' if bold_c else ' b="0"'
            cw = col_widths_in[c_idx]
            cell_pt = hdr_pt if is_hdr else font_pt
            if is_hdr and cw < 0.62:
                cell_pt = min(cell_pt, 10.0)
            sz = int(round(cell_pt * 100))
            paras = [
                f'<a:p><a:pPr algn="{algn}"/><a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                f'<a:solidFill><a:srgbClr val="{txt_c}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/></a:rPr><a:t>{_x(line)}</a:t></a:r></a:p>'
                for line in (str(txt).split("\n") or [""])
            ]
            borders = "".join(
                f'<a:{side} w="9525"><a:solidFill><a:srgbClr val="{T_BORDER}"/></a:solidFill></a:{side}>'
                for side in ("lnL", "lnR", "lnT", "lnB")
            )
            mar_lr = 27000 if cw < 0.62 else 58000
            cells.append(
                f'<a:tc><a:txBody><a:bodyPr wrap="square" anchor="ctr"/><a:lstStyle/>{"".join(paras)}</a:txBody>'
                f'<a:tcPr marL="{mar_lr}" marR="{mar_lr}" marT="36000" marB="36000" anchor="ctr">'
                f'{borders}<a:solidFill><a:srgbClr val="{fill_c}"/></a:solidFill></a:tcPr></a:tc>'
            )
        tr_xml.append(f'<a:tr h="{rh_emu}">{"".join(cells)}</a:tr>')

    frame = (
        f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{sp_id}" name="Tbl{sp_id}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(total_h)}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"><a:tableStyleId>{{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}}</a:tableStyleId></a:tblPr><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xml)}</a:tbl>'
        f'</a:graphicData></a:graphic></p:graphicFrame>'
    )
    return frame, total_h


def _slide_chrome(title_text, slide_num, total_slides, has_logo, is_cover=False):
    """Standard TIEI chrome: crisp white header above electric blue->cyan bar, light canvas below."""
    shapes = []
    if is_cover:
        shapes.append(_rect(2, 0, 0, W_IN, H_IN, fill_hex="FFFFFF"))
        shapes.append(_grad_bar(3, 0.25, 0.56, W_IN - 0.50, 0.08))
    else:
        # White top strip for header title + logo (ZERO overlap with bar)
        shapes.append(_rect(2, 0, 0, W_IN, 0.68, fill_hex="FFFFFF"))
        shapes.append(_rect(3, 0, 0.68, W_IN, H_IN - 0.68, fill_hex=T_BG))
        shapes.append(_grad_bar(4, 0.25, 0.60, W_IN - 0.50, 0.07))
        if title_text:
            t_pt = 26 if len(title_text) <= 46 else (23 if len(title_text) <= 56 else 21)
            shapes.append(_textbox(6, 0.40, 0.08, 10.6, 0.48, [(title_text, t_pt, True, T_TITLE)], anchor="ctr", pad_lr=0, pad_tb=0))
        shapes.append(_rect(7, 0.40, 0.80, 12.53, 0.015, fill_hex=T_BORDER))
    if has_logo:
        shapes.append(_pic(5, "rId2", 11.15, 0.07, 1.85, 0.48))
    shapes.append(_textbox(
        8, 0.40, 7.04, 9.5, 0.34,
        [("Toyota Industries Engine India (TIEI)  |  TPS Action Learning Presentation", 13.5, False, T_MUTED)],
        anchor="ctr", pad_lr=0, pad_tb=0
    ))
    shapes.append(_textbox(
        9, 11.75, 7.02, 1.20, 0.36,
        [(f"{slide_num}/{total_slides}", 19, True, T_TITLE, "r")],
        anchor="ctr", pad_lr=0, pad_tb=0
    ))
    return shapes


def _wrap_slide(shapes_xml):
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{"".join(shapes_xml)}'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>'
    )


def build_presentation_pptx_bytes(board_data, emp_name="", emp_no=""):
    """Builds a 7-slide widescreen .pptx matching the user-approved TIEI standard."""
    b = board_data or {}
    assoc = b.get("training_associate") or f"{emp_name} (#{emp_no})".strip()
    presenter_name = _clean_presenter_name(assoc, emp_name)
    batch = b.get("training_batch") or "-"
    trainer = b.get("training_trainer") or "-"
    classroom = b.get("classroom_summary") or "-"
    revision = b.get("revision") or f"Rev 01 ({datetime.now().strftime('%Y-%m-%d')})"
    challenges = b.get("challenges") or []
    outlook_impl = b.get("outlook_impl") or []
    # Note: '7. Own Outlook After Jishuken-2' is intentionally kept present & BLANK in the exported PPTX
    eval_3m = b.get("eval_3m") or "-"
    eval_kvp = b.get("eval_kvp") or "-"
    eval_37 = b.get("eval_37") or "-"
    eval_38 = b.get("eval_38") or "-"
    eval_39 = b.get("eval_39") or "-"

    feasible_rows = [c for c in challenges if c.get("feasible_p") or c.get("feasible_o")]
    logo_bytes = None
    if os.path.exists(LOGO_PATH):
        with open(LOGO_PATH, "rb") as lf:
            logo_bytes = lf.read()
    has_logo = logo_bytes is not None

    s_x, s_w = 0.40, 12.53
    half = (s_w - 0.35) / 2
    rx = s_x + half + 0.35
    slides_xml = []
    total_slides = 7

    # ------------------------------------------------------------------
    # SLIDE 1: Cover Slide — Elevated White Card + Large Blue T / P / S
    # ------------------------------------------------------------------
    s1 = _slide_chrome("", 1, total_slides, has_logo, is_cover=True)
    s1.append(_rect(21, 0.45, 1.65, 12.43, 3.85, fill_hex=T_CARD, line_hex=T_BORDER, line_pt=1.0, radius=2200))
    s1.append(_rich_textbox(23, 0.55, 1.95, 12.23, 2.30, [
        ("ctr", 10, [
            ("T", 70, True, T_BAR_L),
            ("OYOTA", 42, True, T_ACCENT),
            ("  ", 42, True, T_TITLE),
            ("P", 70, True, T_BAR_L),
            ("RODUCTION", 42, True, T_ACCENT),
            ("  ", 42, True, T_TITLE),
            ("S", 70, True, T_BAR_L),
            ("YSTEM", 42, True, T_ACCENT),
        ]),
        ("ctr", 0, [("Post Learning Assignment", 40, True, T_TITLE)]),
    ], anchor="ctr", pad_lr=0.1, pad_tb=0.04))
    pres_pt = 30 if len(presenter_name) <= 28 else 24
    s1.append(_textbox(
        24, 0.55, 4.65, 12.23, 0.62,
        [(f"Presented by : {presenter_name}", pres_pt, True, T_NAVY, "ctr", 0)],
        anchor="ctr", pad_lr=0.1, pad_tb=0
    ))
    slides_xml.append(_wrap_slide(s1))

    # ------------------------------------------------------------------
    # SLIDE 2: Training Details & Classroom Learning Summary + Yellow Banner
    # ------------------------------------------------------------------
    s2 = _slide_chrome("Training Details & Classroom Learning Summary", 2, total_slides, has_logo)
    s2.append(_rect(20, s_x, 0.96, half, 0.52, fill_hex=T_ACCENT))
    s2.append(_textbox(21, s_x, 0.96, half, 0.52, [("1. Training Details", 22, True, "FFFFFF")], anchor="ctr", pad_lr=0.20, pad_tb=0))
    assoc_pt = 18 if len(assoc) <= 58 else 15.5
    s2.append(_textbox(22, s_x, 1.48, half, 3.75, [
        ("Associate & ID", 18, True, T_DARK_GREEN, "l", 2),
        (assoc, assoc_pt, True, T_TITLE, "l", 12),
        ("Program / Batch & Dates", 18, True, T_DARK_GREEN, "l", 2),
        (batch, 16, False, T_BODY, "l", 12),
        ("Trainer / Venue", 18, True, T_DARK_GREEN, "l", 2),
        (trainer, 16, False, T_BODY, "l", 12),
        ("Revision", 18, True, T_DARK_GREEN, "l", 2),
        (revision, 16, False, T_BODY, "l", 2),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.18))

    s2.append(_rect(23, rx, 0.96, half, 0.52, fill_hex=T_ACCENT2))
    s2.append(_textbox(24, rx, 0.96, half, 0.52, [("2. Classroom Learning Summary", 22, True, "FFFFFF")], anchor="ctr", pad_lr=0.20, pad_tb=0))
    cls_pt = _auto_font_pt(classroom, half, 3.75, candidates=(19, 17.5, 16, 14.5, 13, 11.5), pad_lr=0.22, pad_tb=0.18)
    s2.append(_textbox(25, rx, 1.48, half, 3.75, [
        (classroom, cls_pt, False, T_BODY, "l", 8),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.18))

    s2.append(_textbox(26, s_x, 5.48, s_w, 1.38, [
        ("Program Focus", 24, True, T_TITLE, "l", 3),
        ("Linking structured classroom learning with gemba-based Action Learning to deliver measurable SQEPC results.", 22, False, T_ACCENT, "l", 0),
    ], fill_hex=T_YELLOW, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.24, pad_tb=0.14, anchor="ctr"))
    slides_xml.append(_wrap_slide(s2))

    # ------------------------------------------------------------------
    # SLIDE 3: Action Learning Flow (Phase 1 & Phase 2)
    # ------------------------------------------------------------------
    s3 = _slide_chrome("Action Learning Flow", 3, total_slides, has_logo)
    s3.append(_textbox(20, s_x, 0.90, s_w, 0.42, [("Two-phase journey from worksite observation to TPS certification.", 20, False, T_BODY)], anchor="ctr", pad_lr=0, pad_tb=0))
    steps_p1 = [
        ("1. Komarigoto", "List worksite\nchallenges & SQEPC"),
        ("2. 21 KVP Scan", "Gemba observation\nusing 21 viewpoints"),
        ("3. Apply TPS", "Brainstorm probable\ncountermeasures"),
        ("4. Feasibility", "Check P / O &\nquantify impact"),
        ("5. Implement", "Execute PDCA &\nN+1 to N+3 plan"),
    ]
    cw = (s_w - 4 * 0.30) / 5
    sp_id = 21
    s3.append(_textbox(sp_id, s_x, 1.48, s_w, 0.38, [("PHASE 1  •  Own Worksite Implementation", 20, True, T_ACCENT2)], pad_lr=0, pad_tb=0))
    sp_id += 1
    for i, (hdr, desc) in enumerate(steps_p1):
        bx = s_x + i * (cw + 0.30)
        s3.append(_rect(sp_id, bx, 2.00, cw, 0.68, fill_hex=T_ACCENT))
        s3.append(_textbox(sp_id + 1, bx, 2.00, cw, 0.68, [(hdr, 18, True, "FFFFFF", "ctr", 0)], anchor="ctr", pad_lr=0.05, pad_tb=0))
        s3.append(_textbox(sp_id + 2, bx, 2.68, cw, 1.10, [(desc, 14.5, False, T_BODY, "ctr", 0)], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, anchor="ctr", pad_lr=0.06))
        sp_id += 3
        if i < 4:
            s3.append(_textbox(sp_id, bx + cw + 0.02, 2.12, 0.26, 0.46, [("›", 30, True, T_ACCENT2, "ctr", 0)], anchor="ctr", pad_lr=0, pad_tb=0))
            sp_id += 1

    s3.append(_textbox(sp_id, s_x, 4.10, s_w, 0.40, [("PHASE 2  •  Any Two Internal Jishukens & Final Evaluation", 20, True, T_BAD)], pad_lr=0, pad_tb=0))
    sp_id += 1
    p2_items = [
        ("Internal Jishukens (1 & 2)", "Demonstrate TPS skill across Machining, Assembly, or Logistics"),
        ("Trainer Observation & Reporting", "Review Jishuken report, 3M analysis & 21 KVP application"),
        ("Final Board Review & Certification", "Overall evaluation by Master Trainer → TPS Practitioner"),
    ]
    for j, (lbl, body_t) in enumerate(p2_items):
        ry = 4.64 + j * 0.72
        s3.append(_textbox(sp_id, s_x, ry, 4.10, 0.58, [(lbl, 15, True, "FFFFFF", "ctr", 0)], fill_hex=T_ACCENT2 if j < 2 else T_GOOD, anchor="ctr", pad_lr=0.1))
        s3.append(_textbox(sp_id + 1, s_x + 4.16, ry, 0.28, 0.58, [("›", 28, True, T_ACCENT2, "ctr", 0)], anchor="ctr", pad_lr=0, pad_tb=0))
        s3.append(_textbox(sp_id + 2, s_x + 4.49, ry, s_w - 4.49, 0.58, [(body_t, 15.5, False, T_BODY, "l", 0)], fill_hex=T_SOFT, border_hex=T_BORDER, border_pt=0.75, anchor="ctr", pad_lr=0.20))
        sp_id += 3
    slides_xml.append(_wrap_slide(s3))

    # ------------------------------------------------------------------
    # SLIDE 4: Listing of Own Worksite KOMARIGOTO (Auto-sized Table)
    # ------------------------------------------------------------------
    s4 = _slide_chrome("Listing of Own Worksite KOMARIGOTO (Challenges)", 4, total_slides, has_logo)
    t31 = [["SL no", "Worksite Challenges", "SEQPC", "Current Condition (Target & Actual)", "Impact", "Priority"]]
    for i, c in enumerate(challenges[:12]):
        cats = " / ".join(k for k in ("S", "E", "Q", "P", "C") if (c.get("cat") or {}).get(k)) or "-"
        cond = f"{c.get('target', '')}\n{c.get('actual', '')}".strip() or "-"
        t31.append([
            (str(i + 1), T_CARD, T_TITLE, True, "ctr"),
            c.get("challenge") or "-",
            (cats, T_SOFT, T_TITLE, True, "ctr"),
            cond,
            c.get("impact") or "-",
            (f"P{c.get('priority', i + 1)}", T_CARD, T_ACCENT, True, "ctr"),
        ])
    if len(t31) == 1:
        t31.append(["1", "No challenges listed yet", "-", "-", "-", "-"])
    cols31 = [0.85, 3.83, 1.05, 3.15, 2.75, 0.90]
    f4, h4, rhs4, _ = _auto_table_layout(
        t31, cols31, header_rows=1, font_candidates=(16, 14.5, 13, 12, 11, 10, 9),
        max_total_h=5.75, hdr_bonus=1.0, min_data_h=0.52, min_hdr_h=0.66
    )
    tbl4_xml, _ = _table_shape(20, s_x, 0.96, s_w, cols31, t31, row_heights_in=rhs4, font_pt=f4, hdr_pt=h4)
    s4.append(tbl4_xml)
    slides_xml.append(_wrap_slide(s4))

    # ------------------------------------------------------------------
    # SLIDE 5: Worksite Observation (21 KVP) & Feasibility Check (Auto-sized)
    # ------------------------------------------------------------------
    s5 = _slide_chrome("Worksite Observation (21 KVP) & Feasibility Check", 5, total_slides, has_logo)
    t33 = [["SL no", "Challenge", "21 KVP", "Probable Countermeasure", "P / O", "If Not Feasible, Why?"]]
    for i, c in enumerate(challenges[:12]):
        kvp_str = ", ".join(f"#{k}" for k in (c.get("kvps") or [])) or "-"
        is_f = bool(c.get("feasible_p") or c.get("feasible_o"))
        po_txt = "/".join(lbl for flag, lbl in ((c.get("feasible_p"), "P"), (c.get("feasible_o"), "O")) if flag) or "Not Feasible"
        po_cell = (po_txt, T_GOOD_BG if is_f else T_BAD_BG, T_GOOD if is_f else T_BAD, True, "ctr")
        t33.append([
            (str(i + 1), T_CARD, T_TITLE, True, "ctr"),
            c.get("challenge_33") or c.get("challenge") or "-",
            (kvp_str, T_SOFT, T_ACCENT2, True, "ctr"),
            c.get("countermeasure") or "-",
            po_cell,
            c.get("unfeasible_reason") or "-",
        ])
    if len(t33) == 1:
        t33.append(["1", "-", "-", "-", "-", "-"])
    cols33 = [0.85, 3.05, 1.18, 3.55, 1.25, 2.65]
    f5, h5, rhs5, _ = _auto_table_layout(
        t33, cols33, header_rows=1, font_candidates=(16, 14.5, 13, 12, 11, 10, 9),
        max_total_h=5.75, hdr_bonus=1.0, min_data_h=0.52, min_hdr_h=0.66
    )
    tbl5_xml, _ = _table_shape(20, s_x, 0.96, s_w, cols33, t33, row_heights_in=rhs5, font_pt=f5, hdr_pt=h5)
    s5.append(tbl5_xml)
    slides_xml.append(_wrap_slide(s5))

    # ------------------------------------------------------------------
    # SLIDE 6: Impact & Implementation Plan + 3.6 Outlook + 7. BLANK Box
    # ------------------------------------------------------------------
    s6 = _slide_chrome("Countermeasure Impact & Implementation Plan", 6, total_slides, has_logo)
    t35 = [["SL no", "Feasible Countermeasure", "Impact", "Prio"] + [lbl for _, lbl in WEEKS] + ["Remarks"]]
    for i, c in enumerate(feasible_rows[:10]):
        tl = c.get("timeline") or {}
        wk_cells = [
            ("■", T_GANTT, "FFFFFF", True, "ctr") if tl.get(wk) else ("", T_CARD, T_MUTED, False, "ctr")
            for wk, _ in WEEKS
        ]
        t35.append([
            (str(i + 1), T_CARD, T_TITLE, True, "ctr"),
            c.get("countermeasure") or "-",
            c.get("cm_impact") or "-",
            (f"P{c.get('cm_priority', 1)}", T_SOFT, T_TITLE, True, "ctr"),
        ] + wk_cells + [c.get("remarks") or "-"])
    if len(t35) == 1:
        t35.append(["1", "No feasible countermeasures marked yet", "-", "-"] + [""] * len(WEEKS) + ["-"])
    cols35 = [0.78, 2.75, 1.85, 0.58] + [0.51] * 10 + [1.47]
    f6, h6, rhs6, tbl6_h = _auto_table_layout(
        t35, cols35, header_rows=1, font_candidates=(14, 13, 12, 11, 10, 9, 8.5),
        max_total_h=3.35, hdr_bonus=0.5, min_data_h=0.46, min_hdr_h=0.60
    )
    tbl6_y = 0.94
    tbl6_xml, tbl6_h = _table_shape(20, s_x, tbl6_y, s_w, cols35, t35, row_heights_in=rhs6, font_pt=f6, hdr_pt=h6)
    s6.append(tbl6_xml)

    # Dynamic vertical placement for outlook boxes below the table
    out_hdr_y = min(4.62, max(tbl6_y + tbl6_h + 0.24, 3.85))
    out_box_y = out_hdr_y + 0.44
    out_box_h = max(1.55, 6.82 - out_box_y)

    s6.append(_textbox(21, s_x, out_hdr_y, half, 0.36, [("3.6 Own Outlook After Implementation", 20, True, T_TITLE)], anchor="ctr", pad_lr=0, pad_tb=0))
    s6.append(_rect(22, s_x, out_hdr_y + 0.36, half, 0.04, fill_hex=T_ACCENT))
    impl_entries = outlook_impl[:5] or [{"learning": "-", "observation": "-"}]
    impl_lines_text = "\n".join(f"• {r.get('learning') or '-'}\n  Observe: {r.get('observation') or '-'}" for r in impl_entries)
    impl_pt = _auto_font_pt(impl_lines_text, half, out_box_h, candidates=(17, 15.5, 14, 12.5, 11, 10), pad_lr=0.18, pad_tb=0.12)
    s6.append(_textbox(23, s_x, out_box_y, half, out_box_h, [
        (f"• {r.get('learning') or '-'}\n  Observe: {r.get('observation') or '-'}", impl_pt, False, T_BODY, "l", 6)
        for r in impl_entries
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.18, pad_tb=0.12))

    # Box 7 intentionally kept present and BLANK per standard requirement
    s6.append(_textbox(24, rx, out_hdr_y, half, 0.36, [("7. Own Outlook After Jishuken-2", 20, True, T_TITLE)], anchor="ctr", pad_lr=0, pad_tb=0))
    s6.append(_rect(25, rx, out_hdr_y + 0.36, half, 0.04, fill_hex=T_ACCENT2))
    s6.append(_rect(26, rx, out_box_y, half, out_box_h, fill_hex=T_CARD, line_hex=T_BORDER, line_pt=0.9))
    slides_xml.append(_wrap_slide(s6))

    # ------------------------------------------------------------------
    # SLIDE 7: Master Trainer Evaluation & Conclusion
    # ------------------------------------------------------------------
    s7 = _slide_chrome("Master Trainer Evaluation & Conclusion", 7, total_slides, has_logo)
    s7.append(_rect(20, s_x, 1.00, half, 0.52, fill_hex=T_ACCENT))
    s7.append(_textbox(21, s_x, 1.00, half, 0.52, [("5. Phase-1 Evaluation (Master Trainer)", 21, True, "FFFFFF")], anchor="ctr", pad_lr=0.18, pad_tb=0))
    ev_l_pt = _auto_font_pt(f"3M\n{eval_3m}\n\n21KVP\n{eval_kvp}", half, 3.05, candidates=(22, 19, 17, 15, 13.5, 12), pad_lr=0.22, pad_tb=0.18)
    s7.append(_textbox(22, s_x, 1.52, half, 3.10, [
        ("3M's Identification (Muda / Mura / Muri)", 17.5, True, T_ACCENT2, "l", 3),
        (eval_3m, ev_l_pt, False, T_BODY, "l", 14),
        ("Usage of 21 Kaizen Viewpoints (KVP)", 17.5, True, T_ACCENT2, "l", 3),
        (eval_kvp, ev_l_pt, False, T_BODY, "l", 4),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.18))

    s7.append(_rect(23, rx, 1.00, half, 0.52, fill_hex=T_ACCENT2))
    s7.append(_textbox(24, rx, 1.00, half, 0.52, [("3.7–3.9 Jishuken Evaluation Summary", 21, True, "FFFFFF")], anchor="ctr", pad_lr=0.18, pad_tb=0))
    ev_r_pt = _auto_font_pt(f"3.7\n{eval_37}\n\n3.8\n{eval_38}", half, 3.05, candidates=(22, 19, 17, 15, 13.5, 12), pad_lr=0.22, pad_tb=0.18)
    s7.append(_textbox(25, rx, 1.52, half, 3.10, [
        ("3.7 TPS Skill Demonstration in Two Internal Jishukens", 17.5, True, T_ACCENT2, "l", 3),
        (eval_37, ev_r_pt, False, T_BODY, "l", 14),
        ("3.8 Jishuken Reporting (Master Trainer Observation)", 17.5, True, T_ACCENT2, "l", 3),
        (eval_38, ev_r_pt, False, T_BODY, "l", 4),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.18))

    ev_39_pt = 30 if len(str(eval_39)) <= 32 else (24 if len(str(eval_39)) <= 60 else 18)
    s7.append(_textbox(26, s_x, 4.96, s_w, 1.46, [
        ("3.9  OVERALL PERFORMANCE EVALUATION", 18, True, T_GOOD, "l", 6),
        (eval_39, ev_39_pt, True, T_GOOD, "l", 0),
    ], fill_hex=T_GOOD_BG, border_hex=T_GOOD, border_pt=1.25, pad_lr=0.26, anchor="ctr", radius=1500))
    slides_xml.append(_wrap_slide(s7))

    # Build complete ECMA-376 OOXML package matching Microsoft PowerPoint Office 365
    n = len(slides_xml)
    now_iso = datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    img_ext_ct = '<Default Extension="png" ContentType="image/png"/>' if has_logo else ""
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f'{img_ext_ct}'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/presProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presProps+xml"/>'
        '<Override PartName="/ppt/viewProps.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.viewProps+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        '<Override PartName="/ppt/tableStyles.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.tableStyles+xml"/>'
        '<Override PartName="/docProps/core.xml" ContentType="application/vnd.openxmlformats-package.core-properties+xml"/>'
        '<Override PartName="/docProps/app.xml" ContentType="application/vnd.openxmlformats-officedocument.extended-properties+xml"/>'
        + "".join(
            f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
            for i in range(1, n + 1)
        )
        + '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/metadata/core-properties" Target="docProps/core.xml"/>'
        '<Relationship Id="rId3" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/extended-properties" Target="docProps/app.xml"/>'
        '</Relationships>'
    )
    pres_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
        'saveSubsetFonts="1">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst>'
        + "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, n + 1))
        + f'</p:sldIdLst><p:sldSz cx="{W_EMU}" cy="{H_EMU}"/><p:notesSz cx="6858000" cy="9144000"/>'
        '<p:defaultTextStyle><a:defPPr><a:defRPr lang="en-US"/></a:defPPr></p:defaultTextStyle>'
        '</p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        + "".join(
            f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
            for i in range(1, n + 1)
        )
        + f'<Relationship Id="rId{n + 2}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps" Target="presProps.xml"/>'
        + f'<Relationship Id="rId{n + 3}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps" Target="viewProps.xml"/>'
        + f'<Relationship Id="rId{n + 4}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="theme/theme1.xml"/>'
        + f'<Relationship Id="rId{n + 5}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles" Target="tableStyles.xml"/>'
        + '</Relationships>'
    )
    pres_props_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentationPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main"/>'
    )
    view_props_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:viewPr xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:normalViewPr><p:restoredLeft sz="15620"/><p:restoredTop sz="94660"/></p:normalViewPr>'
        '<p:slideViewPr><p:cSldViewPr><p:cViewPr varScale="1"><p:scale><a:sx n="100" d="100"/><a:sy n="100" d="100"/></p:scale><p:origin x="0" y="0"/></p:cViewPr></p:cSldViewPr></p:slideViewPr>'
        '<p:notesTextViewPr><p:cViewPr><p:scale><a:sx n="100" d="100"/><a:sy n="100" d="100"/></p:scale><p:origin x="0" y="0"/></p:cViewPr></p:notesTextViewPr>'
        '<p:gridSpacing cx="72008" cy="72008"/>'
        '</p:viewPr>'
    )
    table_styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:tblStyleLst xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" def="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}">'
        '<a:tblStyle styleId="{5C22544A-7EE6-4342-B048-85BDC9FD1C3A}" styleName="Medium Style 2 - Accent 1">'
        '<a:wholeTbl><a:tcTxStyle><a:fontRef idx="minor"><a:schemeClr val="dk1"/></a:fontRef><a:schemeClr val="dk1"/></a:tcTxStyle>'
        '<a:tcStyle><a:tcBdr/><a:fill><a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill></a:fill></a:tcStyle></a:wholeTbl>'
        '<a:firstRow><a:tcTxStyle b="on"><a:fontRef idx="minor"><a:schemeClr val="lt1"/></a:fontRef><a:schemeClr val="lt1"/></a:tcTxStyle>'
        f'<a:tcStyle><a:tcBdr/><a:fill><a:solidFill><a:srgbClr val="{T_ACCENT}"/></a:solidFill></a:fill></a:tcStyle></a:firstRow>'
        '</a:tblStyle>'
        '</a:tblStyleLst>'
    )
    core_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<cp:coreProperties xmlns:cp="http://schemas.openxmlformats.org/package/2006/metadata/core-properties" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" '
        'xmlns:dcterms="http://purl.org/dc/terms/" '
        'xmlns:dcmitype="http://purl.org/dc/dcmitype/" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        f'<dc:title>TPS Presentation Board - {_x(emp_name or emp_no)}</dc:title>'
        '<dc:creator>TIEI TPS Competency Portal</dc:creator>'
        '<cp:lastModifiedBy>TIEI TPS Competency Portal</cp:lastModifiedBy>'
        '<cp:revision>1</cp:revision>'
        f'<dcterms:created xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:created>'
        f'<dcterms:modified xsi:type="dcterms:W3CDTF">{now_iso}</dcterms:modified>'
        '</cp:coreProperties>'
    )
    app_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/extended-properties" '
        'xmlns:vt="http://schemas.openxmlformats.org/officeDocument/2006/docPropsVTypes">'
        '<Application>Microsoft Office PowerPoint</Application>'
        '<PresentationFormat>Widescreen</PresentationFormat>'
        f'<Slides>{n}</Slides>'
        '<Notes>0</Notes>'
        '<HiddenSlides>0</HiddenSlides>'
        '<Company>Toyota Industries Engine India Pvt. Ltd.</Company>'
        '<AppVersion>16.0000</AppVersion>'
        '</Properties>'
    )
    logo_rel = '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/image" Target="../media/tiei_logo.png"/>' if has_logo else ""
    slide_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        f'{logo_rel}</Relationships>'
    )
    master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" '
        'accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        '<p:txStyles>'
        '<p:titleStyle><a:lvl1pPr algn="l"><a:defRPr sz="3200"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mj-lt"/></a:defRPr></a:lvl1pPr></p:titleStyle>'
        '<p:bodyStyle><a:lvl1pPr><a:defRPr sz="1800"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr></p:bodyStyle>'
        '<p:otherStyle><a:defPPr><a:defRPr lang="en-US"/></a:defPPr><a:lvl1pPr><a:defRPr sz="1400"><a:solidFill><a:schemeClr val="tx1"/></a:solidFill><a:latin typeface="+mn-lt"/></a:defRPr></a:lvl1pPr></p:otherStyle>'
        '</p:txStyles>'
        '</p:sldMaster>'
    )
    master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        '</Relationships>'
    )
    layout_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank" preserve="1">'
        '<p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>'
    )
    layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        '</Relationships>'
    )
    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="TIEI Modern Clean Blue">'
        '<a:themeElements><a:clrScheme name="TIEI">'
        '<a:dk1><a:srgbClr val="14243A"/></a:dk1><a:lt1><a:srgbClr val="FFFFFF"/></a:lt1>'
        '<a:dk2><a:srgbClr val="0B2E59"/></a:dk2><a:lt2><a:srgbClr val="F4F7FA"/></a:lt2>'
        f'<a:accent1><a:srgbClr val="{T_ACCENT}"/></a:accent1><a:accent2><a:srgbClr val="{T_ACCENT2}"/></a:accent2>'
        f'<a:accent3><a:srgbClr val="{T_GOOD}"/></a:accent3><a:accent4><a:srgbClr val="{T_BAD}"/></a:accent4>'
        '<a:accent5><a:srgbClr val="F58220"/></a:accent5><a:accent6><a:srgbClr val="64748B"/></a:accent6>'
        '<a:hlink><a:srgbClr val="006BB6"/></a:hlink><a:folHlink><a:srgbClr val="475569"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="Office">'
        '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="Office">'
        '<a:fillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '</a:fillStyleLst>'
        '<a:lnStyleLst>'
        '<a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '<a:ln w="28575"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
        '</a:lnStyleLst>'
        '<a:effectStyleLst>'
        '<a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle>'
        '<a:effectStyle><a:effectLst/></a:effectStyle>'
        '</a:effectStyleLst>'
        '<a:bgFillStyleLst>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
        '</a:bgFillStyleLst>'
        '</a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("docProps/core.xml", core_xml)
        zf.writestr("docProps/app.xml", app_xml)
        zf.writestr("ppt/presentation.xml", pres_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
        zf.writestr("ppt/presProps.xml", pres_props_xml)
        zf.writestr("ppt/viewProps.xml", view_props_xml)
        zf.writestr("ppt/tableStyles.xml", table_styles_xml)
        zf.writestr("ppt/slideMasters/slideMaster1.xml", master_xml)
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", master_rels)
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", layout_xml)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", layout_rels)
        zf.writestr("ppt/theme/theme1.xml", theme_xml)
        if has_logo:
            zf.writestr("ppt/media/tiei_logo.png", logo_bytes)
        for i, s_xml in enumerate(slides_xml, 1):
            zf.writestr(f"ppt/slides/slide{i}.xml", s_xml)
            zf.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", slide_rels)
    return buf.getvalue()
