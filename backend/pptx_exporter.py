"""
Zero-dependency OOXML PowerPoint (.pptx) exporter for TIEI TPS Action Learning Presentation Boards.
Template D — TIEI Modern Clean Blue:
  - Airy light canvas (#F4F7FA), slim Blue (#006BB6) -> Teal (#009D91) top accent bar
  - Embedded TIEI India logo top-right on every slide
  - Elevated white cards with thin #CBD5E1 borders
  - Deep navy (#0B2E59) titles, blue/teal headers, red/green feasibility badges
  - 7 widescreen (16:9) slides matching the company standard flow with X/7 pagination
"""

from datetime import datetime
import io
import os
import zipfile
from xml.sax.saxutils import escape as _xml_escape

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
LOGO_PATH = os.path.abspath(os.path.join(BASE_DIR, "..", "frontend", "static", "img", "tiei_logo.png"))

W_IN = 13.333
H_IN = 7.5
INCH = 914400
W_EMU = int(W_IN * INCH)
H_EMU = int(H_IN * INCH)

# Template D — TIEI Modern Clean Blue Palette
T_BG = "F4F7FA"
T_CARD = "FFFFFF"
T_SOFT = "EBF3FB"
T_BORDER = "CBD5E1"
T_BAR_L = "006BB6"
T_BAR_R = "009D91"
T_TITLE = "0B2E59"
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
        f'<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp>'
    )


def _pic(sp_id, r_id, x, y, w, h):
    return (
        f'<p:pic><p:nvPicPr><p:cNvPr id="{sp_id}" name="Logo{sp_id}"/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{r_id}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>'
    )


def _textbox(sp_id, x, y, w, h, lines, fill_hex=None, border_hex=None, border_pt=0.75,
             align="l", anchor="t", pad_lr=0.12, pad_tb=0.07, radius=None):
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
            pt = item[1] if len(item) > 1 else 10
            bold = item[2] if len(item) > 2 else False
            color = item[3] if len(item) > 3 else T_BODY
            p_align = item[4] if len(item) > 4 else align
            space_after = item[5] if len(item) > 5 else 2
        else:
            txt, pt, bold, color, p_align, space_after = str(item), 10, False, T_BODY, align, 2
        b_attr = ' b="1"' if bold else ' b="0"'
        sz = int(pt * 100)
        for sub in (str(txt or "").split("\n") or [""]):
            paras.append(
                f'<a:p><a:pPr algn="{p_align}"><a:spcAft><a:spcPts val="{int(space_after * 100)}"/></a:spcAft></a:pPr>'
                f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/></a:rPr>'
                f'<a:t>{_x(sub)}</a:t></a:r></a:p>'
            )
    if not paras:
        paras.append('<a:p><a:endParaRPr lang="en-US" sz="1000"/></a:p>')
    return (
        f'<p:sp><p:nvSpPr><p:cNvPr id="{sp_id}" name="TB{sp_id}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></a:xfrm>'
        f'<a:prstGeom prst="{prst}">{adj}</a:prstGeom>{fill}{ln}</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" anchor="{anchor}" lIns="{_emu(pad_lr)}" rIns="{_emu(pad_lr)}" tIns="{_emu(pad_tb)}" bIns="{_emu(pad_tb)}"/>'
        f'<a:lstStyle/>{"".join(paras)}</p:txBody></p:sp>'
    )


def _table_shape(sp_id, x, y, w, h, col_widths_in, rows_data, header_rows=1, font_pt=9.5, hdr_pt=9.5):
    grid_cols = "".join(f'<a:gridCol w="{_emu(cw)}"/>' for cw in col_widths_in)
    row_h_in = max(0.28, h / max(len(rows_data), 1))
    row_h_emu = _emu(row_h_in)

    tr_xml = []
    for r_idx, row in enumerate(rows_data):
        is_hdr = r_idx < header_rows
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
            sz = int((hdr_pt if is_hdr else font_pt) * 100)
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
            cells.append(
                f'<a:tc><a:txBody><a:bodyPr wrap="square" anchor="ctr"/><a:lstStyle/>{"".join(paras)}</a:txBody>'
                f'<a:tcPr marL="54000" marR="54000" marT="32000" marB="32000" anchor="ctr">'
                f'{borders}<a:solidFill><a:srgbClr val="{fill_c}"/></a:solidFill></a:tcPr></a:tc>'
            )
        tr_xml.append(f'<a:tr h="{row_h_emu}">{"".join(cells)}</a:tr>')

    return (
        f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{sp_id}" name="Tbl{sp_id}"/>'
        f'<p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{_emu(x)}" y="{_emu(y)}"/><a:ext cx="{_emu(w)}" cy="{_emu(h)}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xml)}</a:tbl>'
        f'</a:graphicData></a:graphic></p:graphicFrame>'
    )


def _slide_chrome(title_text, slide_num, total_slides, has_logo, is_cover=False):
    """Template D chrome: light airy #F4F7FA bg, Blue->Teal slim top bar, logo top-right, pagination."""
    shapes = [
        _rect(2, 0, 0, W_IN, H_IN, fill_hex=T_BG),
        _rect(3, 0, 0, 8.2, 0.08, fill_hex=T_BAR_L),
        _rect(4, 8.2, 0, W_IN - 8.2, 0.08, fill_hex=T_BAR_R),
    ]
    if has_logo:
        shapes.append(_pic(5, "rId2", 11.65, 0.24, 1.35, 0.37))
    if not is_cover and title_text:
        shapes.append(_textbox(6, 0.45, 0.26, 10.9, 0.48, [(title_text, 21, True, T_TITLE)], pad_lr=0, pad_tb=0))
        shapes.append(_rect(7, 0.45, 0.82, 12.43, 0.02, fill_hex=T_BORDER))
    shapes.append(_textbox(
        8, 0.45, 7.06, 9.5, 0.3,
        [("Toyota Industries Engine India (TIEI)  |  TPS Action Learning Presentation", 8.5, False, T_MUTED)],
        pad_lr=0, pad_tb=0
    ))
    shapes.append(_textbox(
        9, 11.8, 7.04, 1.15, 0.32,
        [(f"{slide_num}/{total_slides}", 10.5, True, T_TITLE, "r")],
        pad_lr=0, pad_tb=0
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
    """Builds a 7-slide widescreen .pptx using Template D (TIEI Modern Clean Blue)."""
    b = board_data or {}
    assoc = b.get("training_associate") or f"{emp_name} (#{emp_no})".strip()
    batch = b.get("training_batch") or "-"
    trainer = b.get("training_trainer") or "-"
    classroom = b.get("classroom_summary") or "-"
    revision = b.get("revision") or f"Rev 01 ({datetime.now().strftime('%Y-%m-%d')})"
    challenges = b.get("challenges") or []
    outlook_impl = b.get("outlook_impl") or []
    outlook_j2 = b.get("outlook_j2") or []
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

    s_x, s_w = 0.45, 12.43
    half = (s_w - 0.33) / 2
    rx = s_x + half + 0.33
    slides_xml = []
    total_slides = 7

    # ------------------------------------------------------------------
    # SLIDE 1: Cover Slide (Template D elevated white card)
    # ------------------------------------------------------------------
    s1 = _slide_chrome("", 1, total_slides, has_logo, is_cover=True)
    s1.append(_textbox(20, s_x, 0.72, 9.0, 0.45, [("Toyota Industries Engine India (TIEI)", 13, True, T_ACCENT)], pad_lr=0))
    s1.append(_rect(21, s_x, 1.75, s_w, 3.75, fill_hex=T_CARD, line_hex=T_BORDER, line_pt=1.0, radius=2200))
    s1.append(_rect(22, s_x + 4.7, 2.38, 3.03, 0.06, fill_hex=T_BAR_R))
    s1.append(_textbox(23, s_x, 2.62, s_w, 1.0, [("TPS Action Learning Presentation Board", 32, True, T_TITLE, "ctr")], pad_lr=0))
    s1.append(_textbox(24, s_x, 3.65, s_w, 0.5, [(assoc, 17, True, T_ACCENT2, "ctr")], pad_lr=0))
    s1.append(_textbox(25, s_x, 4.25, s_w, 0.45, [(batch, 12.5, False, T_MUTED, "ctr")], pad_lr=0))
    s1.append(_textbox(26, s_x, 5.95, s_w, 0.45, [(f"| {revision} |   Trainer: {trainer}", 13, True, T_TITLE, "r")], pad_lr=0))
    slides_xml.append(_wrap_slide(s1))

    # ------------------------------------------------------------------
    # SLIDE 2: 1. Training Details & 2. Classroom Learning Summary
    # ------------------------------------------------------------------
    s2 = _slide_chrome("1. Training Details & 2. Classroom Learning Summary", 2, total_slides, has_logo)
    s2.append(_rect(20, s_x, 1.25, half, 0.5, fill_hex=T_ACCENT))
    s2.append(_textbox(21, s_x, 1.25, half, 0.5, [("1. Training Details", 14, True, "FFFFFF")], anchor="ctr", pad_lr=0.18))
    s2.append(_textbox(22, s_x, 1.75, half, 3.7, [
        ("Associate & ID", 9.5, True, T_MUTED, "l", 1),
        (assoc, 12.5, True, T_TITLE, "l", 12),
        ("Program / Batch & Dates", 9.5, True, T_MUTED, "l", 1),
        (batch, 11.5, False, T_BODY, "l", 12),
        ("Trainer / Venue", 9.5, True, T_MUTED, "l", 1),
        (trainer, 11.5, False, T_BODY, "l", 12),
        ("Revision", 9.5, True, T_MUTED, "l", 1),
        (revision, 11.5, False, T_BODY, "l", 4),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.2))

    s2.append(_rect(23, rx, 1.25, half, 0.5, fill_hex=T_ACCENT2))
    s2.append(_textbox(24, rx, 1.25, half, 0.5, [("2. Classroom Learning Summary", 14, True, "FFFFFF")], anchor="ctr", pad_lr=0.18))
    s2.append(_textbox(25, rx, 1.75, half, 3.7, [
        (classroom, 12, False, T_BODY, "l", 8),
    ], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, pad_lr=0.22, pad_tb=0.2))

    s2.append(_textbox(26, s_x, 5.82, s_w, 0.85, [
        ("Program Focus", 11, True, T_TITLE, "l", 2),
        ("Linking structured classroom learning with gemba-based Action Learning to deliver measurable SQEPC results.", 11, False, T_ACCENT, "l", 0),
    ], fill_hex=T_SOFT, border_hex=T_BORDER, border_pt=0.75, pad_lr=0.22, anchor="ctr"))
    slides_xml.append(_wrap_slide(s2))

    # ------------------------------------------------------------------
    # SLIDE 3: 3. Action Learning Flow (Phase 1 & Phase 2)
    # ------------------------------------------------------------------
    s3 = _slide_chrome("3. Action Learning Flow", 3, total_slides, has_logo)
    s3.append(_textbox(20, s_x, 1.05, s_w, 0.36, [("Two-phase journey from worksite observation to TPS certification.", 12.5, False, T_MUTED)], pad_lr=0))
    steps_p1 = [
        ("1. Komarigoto", "List worksite\nchallenges & SQEPC"),
        ("2. 21 KVP Scan", "Gemba observation\nusing 21 viewpoints"),
        ("3. Apply TPS", "Brainstorm probable\ncountermeasures"),
        ("4. Feasibility", "Check P / O &\nquantify impact"),
        ("5. Implement", "Execute PDCA &\nN+1 to N+3 plan"),
    ]
    cw = (s_w - 4 * 0.28) / 5
    sp_id = 21
    s3.append(_textbox(sp_id, s_x, 1.62, s_w, 0.32, [("PHASE 1  •  Own Worksite Implementation", 11, True, T_ACCENT2)], pad_lr=0))
    sp_id += 1
    for i, (hdr, desc) in enumerate(steps_p1):
        bx = s_x + i * (cw + 0.28)
        s3.append(_rect(sp_id, bx, 2.02, cw, 0.66, fill_hex=T_ACCENT))
        s3.append(_textbox(sp_id + 1, bx, 2.02, cw, 0.66, [(hdr, 12, True, "FFFFFF", "ctr")], anchor="ctr", pad_lr=0.05))
        s3.append(_textbox(sp_id + 2, bx, 2.68, cw, 1.05, [(desc, 11, False, T_BODY, "ctr")], fill_hex=T_CARD, border_hex=T_BORDER, border_pt=0.9, anchor="ctr", pad_lr=0.06))
        sp_id += 3
        if i < 4:
            s3.append(_textbox(sp_id, bx + cw + 0.02, 2.15, 0.24, 0.45, [("›", 22, True, T_ACCENT2, "ctr")], anchor="ctr", pad_lr=0))
            sp_id += 1

    s3.append(_textbox(sp_id, s_x, 4.18, s_w, 0.32, [("PHASE 2  •  Any Two Internal Jishukens & Final Evaluation", 11, True, T_BAD)], pad_lr=0))
    sp_id += 1
    p2_items = [
        ("Internal Jishukens (1 & 2)", "Demonstrate TPS skill across Machining, Assembly, or Logistics"),
        ("Trainer Observation & Reporting", "Review Jishuken report, 3M analysis & 21 KVP application"),
        ("Final Board Review & Certification", "Overall evaluation by Master Trainer → TPS Practitioner"),
    ]
    for j, (lbl, body_t) in enumerate(p2_items):
        ry = 4.62 + j * 0.72
        s3.append(_textbox(sp_id, s_x, ry, 3.85, 0.56, [(lbl, 11.5, True, "FFFFFF", "ctr")], fill_hex=T_ACCENT2 if j < 2 else T_GOOD, anchor="ctr"))
        s3.append(_textbox(sp_id + 1, s_x + 3.92, ry, 0.28, 0.56, [("›", 20, True, T_ACCENT2, "ctr")], anchor="ctr", pad_lr=0))
        s3.append(_textbox(sp_id + 2, s_x + 4.25, ry, s_w - 4.25, 0.56, [(body_t, 11.5, False, T_BODY, "l")], fill_hex=T_SOFT, border_hex=T_BORDER, border_pt=0.75, anchor="ctr", pad_lr=0.18))
        sp_id += 3
    slides_xml.append(_wrap_slide(s3))

    # ------------------------------------------------------------------
    # SLIDE 4: 3.1. Listing of Own Worksite KOMARIGOTO
    # ------------------------------------------------------------------
    s4 = _slide_chrome("3.1. Listing of Own Worksite KOMARIGOTO (Challenges)", 4, total_slides, has_logo)
    t31 = [["Sno", "Worksite Challenges", "SEQPC", "Current Condition (Target & Actual)", "Impact", "Priority"]]
    for i, c in enumerate(challenges[:10]):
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
    s4.append(_table_shape(20, s_x, 1.18, s_w, 5.45, [0.58, 3.85, 1.05, 3.15, 2.9, 0.9], t31, font_pt=10, hdr_pt=10))
    slides_xml.append(_wrap_slide(s4))

    # ------------------------------------------------------------------
    # SLIDE 5: 3.2 (21 KVP) & 3.3 Countermeasures + Feasibility
    # ------------------------------------------------------------------
    s5 = _slide_chrome("3.2 Worksite Observation (21 KVP) & 3.3 Feasibility Check", 5, total_slides, has_logo)
    t33 = [["Sno", "Challenge", "21 KVP", "Probable Countermeasure", "P / O", "If Not Feasible, Why?"]]
    for i, c in enumerate(challenges[:10]):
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
    s5.append(_table_shape(20, s_x, 1.18, s_w, 5.45, [0.58, 3.1, 1.25, 3.55, 1.25, 2.7], t33, font_pt=9.5, hdr_pt=10))
    slides_xml.append(_wrap_slide(s5))

    # ------------------------------------------------------------------
    # SLIDE 6: 3.4 & 3.5 Impact & Gantt Plan + 3.6 & 7 Own Outlook
    # ------------------------------------------------------------------
    s6 = _slide_chrome("3.4 & 3.5. Countermeasure Impact & Implementation Plan", 6, total_slides, has_logo)
    t35 = [["Sno", "Feasible Countermeasure", "Impact", "Prio"] + [lbl for _, lbl in WEEKS] + ["Remarks"]]
    for i, c in enumerate(feasible_rows[:8]):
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
    cols35 = [0.48, 2.85, 1.85, 0.55] + [0.52] * 10 + [1.5]
    s6.append(_table_shape(20, s_x, 1.12, s_w, 3.25, cols35, t35, font_pt=9, hdr_pt=8))

    s6.append(_textbox(21, s_x, 4.62, half, 0.34, [("3.6 Own Outlook After Implementation", 11.5, True, T_TITLE)], pad_lr=0))
    s6.append(_rect(22, s_x, 4.96, half, 0.04, fill_hex=T_ACCENT))
    s6.append(_textbox(23, s_x, 5.06, half, 1.72, [
        (f"• {r.get('learning') or '-'}\n  Observe: {r.get('observation') or '-'}", 10, False, T_BODY, "l", 6)
        for r in (outlook_impl[:4] or [{"learning": "-", "observation": "-"}])
    ], fill_hex=T_CARD, border_hex=T_BORDER, pad_lr=0.16, pad_tb=0.12))

    s6.append(_textbox(24, rx, 4.62, half, 0.34, [("7. Own Outlook After Jishuken-2", 11.5, True, T_TITLE)], pad_lr=0))
    s6.append(_rect(25, rx, 4.96, half, 0.04, fill_hex=T_ACCENT2))
    s6.append(_textbox(26, rx, 5.06, half, 1.72, [
        (f"• {r.get('learning') or '-'}\n  Observe: {r.get('observation') or '-'}", 10, False, T_BODY, "l", 6)
        for r in (outlook_j2[:4] or [{"learning": "-", "observation": "-"}])
    ], fill_hex=T_CARD, border_hex=T_BORDER, pad_lr=0.16, pad_tb=0.12))
    slides_xml.append(_wrap_slide(s6))

    # ------------------------------------------------------------------
    # SLIDE 7: 5 & 3.7–3.9 Master Trainer Evaluation & Overall Banner
    # ------------------------------------------------------------------
    s7 = _slide_chrome("5 & 3.7–3.9. Master Trainer Evaluation & Conclusion", 7, total_slides, has_logo)
    s7.append(_rect(20, s_x, 1.25, half, 0.48, fill_hex=T_ACCENT))
    s7.append(_textbox(21, s_x, 1.25, half, 0.48, [("5. Phase-1 Evaluation (Master Trainer)", 13, True, "FFFFFF")], anchor="ctr", pad_lr=0.16))
    s7.append(_textbox(22, s_x, 1.73, half, 2.85, [
        ("3M's Identification (Muda / Mura / Muri)", 10, True, T_ACCENT2, "l", 2),
        (eval_3m, 11.5, False, T_BODY, "l", 14),
        ("Usage of 21 Kaizen Viewpoints (KVP)", 10, True, T_ACCENT2, "l", 2),
        (eval_kvp, 11.5, False, T_BODY, "l", 4),
    ], fill_hex=T_CARD, border_hex=T_BORDER, pad_lr=0.2, pad_tb=0.2))

    s7.append(_rect(23, rx, 1.25, half, 0.48, fill_hex=T_ACCENT2))
    s7.append(_textbox(24, rx, 1.25, half, 0.48, [("3.7–3.9 Jishuken Evaluation Summary", 13, True, "FFFFFF")], anchor="ctr", pad_lr=0.16))
    s7.append(_textbox(25, rx, 1.73, half, 2.85, [
        ("3.7 TPS Skill Demonstration in Two Internal Jishukens", 10, True, T_ACCENT2, "l", 2),
        (eval_37, 11.5, False, T_BODY, "l", 12),
        ("3.8 Jishuken Reporting (Master Trainer Observation)", 10, True, T_ACCENT2, "l", 2),
        (eval_38, 11.5, False, T_BODY, "l", 4),
    ], fill_hex=T_CARD, border_hex=T_BORDER, pad_lr=0.2, pad_tb=0.2))

    s7.append(_textbox(26, s_x, 4.98, s_w, 1.32, [
        ("3.9  OVERALL PERFORMANCE EVALUATION", 11, True, T_GOOD, "l", 4),
        (eval_39, 18, True, T_GOOD, "l", 0),
    ], fill_hex=T_GOOD_BG, border_hex=T_GOOD, border_pt=1.25, pad_lr=0.25, anchor="ctr", radius=1500))
    slides_xml.append(_wrap_slide(s7))

    # Build OOXML package
    n = len(slides_xml)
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
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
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
        '</Relationships>'
    )
    # Also keep legacy theme relationship in slideMaster ONLY (standard OOXML)
    pres_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        '<p:sldIdLst>'
        + "".join(f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>' for i in range(1, n + 1))
        + f'</p:sldIdLst><p:sldSz cx="{W_EMU}" cy="{H_EMU}" type="custom"/><p:notesSz cx="6858000" cy="9144000"/></p:presentation>'
    )
    pres_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        + "".join(
            f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
            for i in range(1, n + 1)
        )
        + '</Relationships>'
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
        '<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles>'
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
    # ECMA-376 strict theme: majorFont/minorFont require latin + ea + cs;
    # fillStyleLst, lnStyleLst, effectStyleLst, bgFillStyleLst each require 3 entries.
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
        zf.writestr("ppt/presentation.xml", pres_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", pres_rels)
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
