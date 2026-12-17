"""
Zero-dependency OOXML PowerPoint (.pptx) exporter for TIEI TPS Action Learning Presentation Boards.
Generates Slide 1 (Master 1-Slide Board Layout: 1 through 3.9) plus Slides 2-7 (Full Detailed Deck).
"""

import io
import zipfile
from xml.sax.saxutils import escape as _xml_escape

W_EMU = 12192000  # 13.333 in (16:9 widescreen)
H_EMU = 6858000   # 7.5 in
INCH = 914400

WEEKS = [
    ("N1W3", "N+1 W3"),
    ("N1W4", "N+1 W4"),
    ("N2W1", "N+2 W1"),
    ("N2W2", "N+2 W2"),
    ("N2W3", "N+2 W3"),
    ("N2W4", "N+2 W4"),
    ("N3W1", "N+3 W1"),
    ("N3W2", "N+3 W2"),
    ("N3W3", "N+3 W3"),
    ("N3W4", "N+3 W4"),
]


def _x(val):
    return _xml_escape(str(val or ""), {'"': "&quot;", "'": "&apos;"})


def _textbox(sp_id, x_in, y_in, w_in, h_in, lines, fill_hex=None, border_hex=None):
    """Creates a clean rectangular text box with formatted paragraphs."""
    x = int(x_in * INCH)
    y = int(y_in * INCH)
    w = int(w_in * INCH)
    h = int(h_in * INCH)

    fill_xml = (
        f'<a:solidFill><a:srgbClr val="{fill_hex}"/></a:solidFill>'
        if fill_hex
        else "<a:noFill/>"
    )
    ln_xml = (
        f'<a:ln w="9525"><a:solidFill><a:srgbClr val="{border_hex}"/></a:solidFill></a:ln>'
        if border_hex
        else '<a:ln><a:noFill/></a:ln>'
    )

    paras = []
    for item in lines:
        if isinstance(item, tuple):
            txt, pt, bold, color = item
        else:
            txt, pt, bold, color = str(item), 10, False, "14243A"
        b_attr = ' b="1"' if bold else ' b="0"'
        sz = int(pt * 100)
        for subline in (str(txt or "").split("\n") or [""]):
            paras.append(
                f'<a:p><a:pPr marL="0" indent="0"/>'
                f'<a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
                f'<a:latin typeface="Calibri"/>'
                f'</a:rPr><a:t>{_x(subline)}</a:t></a:r></a:p>'
            )
    if not paras:
        paras.append('<a:p><a:endParaRPr lang="en-US" sz="1000"/></a:p>')

    return (
        f'<p:sp>'
        f'<p:nvSpPr><p:cNvPr id="{sp_id}" name="Box {sp_id}"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr>'
        f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
        f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
        f'{fill_xml}{ln_xml}'
        f'</p:spPr>'
        f'<p:txBody><a:bodyPr wrap="square" lIns="54000" tIns="36000" rIns="54000" bIns="36000" anchor="t"/>'
        f'<a:lstStyle/>{"".join(paras)}</p:txBody>'
        f'</p:sp>'
    )


def _table_shape(sp_id, x_in, y_in, w_in, h_in, col_widths_in, rows_data, header_rows=1):
    """Creates a native PowerPoint table (<a:tbl>) with clean borders and headers."""
    x = int(x_in * INCH)
    y = int(y_in * INCH)
    w = int(w_in * INCH)
    h = int(h_in * INCH)

    grid_cols = "".join(f'<a:gridCol w="{int(cw * INCH)}"/>' for cw in col_widths_in)
    row_h_in = max(0.28, h_in / max(len(rows_data), 1))
    row_h_emu = int(row_h_in * INCH)

    tr_xml = []
    for r_idx, row in enumerate(rows_data):
        is_hdr = r_idx < header_rows
        cells = []
        for c_idx in range(len(col_widths_in)):
            cell_val = row[c_idx] if c_idx < len(row) else ""
            if isinstance(cell_val, tuple):
                txt, fill_c, txt_c, bold_c = cell_val
            else:
                txt = str(cell_val or "")
                fill_c = "123D65" if is_hdr else ("F8FAFC" if r_idx % 2 == 1 else "FFFFFF")
                txt_c = "FFFFFF" if is_hdr else "14243A"
                bold_c = is_hdr
            b_attr = ' b="1"' if bold_c else ' b="0"'
            sz = 900 if is_hdr else 850
            paras = []
            for line in (str(txt).split("\n") or [""]):
                paras.append(
                    f'<a:p><a:r><a:rPr lang="en-US" sz="{sz}"{b_attr}>'
                    f'<a:solidFill><a:srgbClr val="{txt_c}"/></a:solidFill>'
                    f'<a:latin typeface="Calibri"/>'
                    f'</a:rPr><a:t>{_x(line)}</a:t></a:r></a:p>'
                )
            border_color = "CBD5E1"
            borders = "".join(
                f'<a:{side} w="6350"><a:solidFill><a:srgbClr val="{border_color}"/></a:solidFill></a:{side}>'
                for side in ("lnL", "lnR", "lnT", "lnB")
            )
            cells.append(
                f'<a:tc><a:txBody><a:bodyPr wrap="square"/><a:lstStyle/>{"".join(paras)}</a:txBody>'
                f'<a:tcPr marL="45720" marR="45720" marT="27432" marB="27432" anchor="ctr">'
                f'{borders}<a:solidFill><a:srgbClr val="{fill_c}"/></a:solidFill></a:tcPr></a:tc>'
            )
        tr_xml.append(f'<a:tr h="{row_h_emu}">{"".join(cells)}</a:tr>')

    return (
        f'<p:graphicFrame>'
        f'<p:nvGraphicFramePr><p:cNvPr id="{sp_id}" name="Table {sp_id}"/><p:cNvGraphicFramePr><a:graphicFrameLocks noGrp="1"/></p:cNvGraphicFramePr><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table">'
        f'<a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid_cols}</a:tblGrid>{"".join(tr_xml)}</a:tbl>'
        f'</a:graphicData></a:graphic>'
        f'</p:graphicFrame>'
    )


def _wrap_slide(shapes_xml, title_text, footer_text):
    hdr = _textbox(
        2, 0.3, 0.15, 12.73, 0.55,
        [(title_text, 15, True, "FFFFFF")],
        fill_hex="123D65", border_hex="092746"
    )
    ftr = _textbox(
        3, 0.3, 7.12, 12.73, 0.28,
        [(footer_text, 8.5, False, "64748B")],
        fill_hex="F4F7FA", border_hex="E2E8F0"
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        f'{hdr}{"".join(shapes_xml)}{ftr}'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:sld>'
    )


def build_presentation_pptx_bytes(board_data, emp_name="", emp_no=""):
    """Builds a multi-slide .pptx byte stream from the Presentation Board dictionary."""
    b = board_data or {}
    assoc = b.get("training_associate") or f"{emp_name} (#{emp_no})".strip()
    batch = b.get("training_batch") or "-"
    trainer = b.get("training_trainer") or "-"
    classroom = b.get("classroom_summary") or "-"
    revision = b.get("revision") or "-"
    flow = b.get("action_learning_flow") or "-"
    challenges = b.get("challenges") or []
    outlook_impl = b.get("outlook_impl") or []
    outlook_j2 = b.get("outlook_j2") or []
    eval_3m = b.get("eval_3m") or "-"
    eval_kvp = b.get("eval_kvp") or "-"
    eval_37 = b.get("eval_37") or "-"
    eval_38 = b.get("eval_38") or "-"
    eval_39 = b.get("eval_39") or "-"

    footer = f"Toyota Industries Engine India (TIEI)  |  TPS Competency Portal  |  {assoc}  |  {revision}"

    all_kvps = sorted({int(k) for c in challenges for k in (c.get("kvps") or []) if str(k).isdigit()})
    feasible_rows = [c for c in challenges if c.get("feasible_p") or c.get("feasible_o")]

    slides_xml = []

    # ------------------------------------------------------------------
    # SLIDE 1: Master 1-Slide Board Layout (3 x 4 Grid: 1 through 3.9)
    # ------------------------------------------------------------------
    s1_boxes = []
    grid_items = [
        ("1. Training Details :-", f"Associate: {assoc}\nProgram: {batch}\nTrainer: {trainer}"),
        ("2. Classroom Learning Summary :-", f"{classroom}\nRevision: {revision}"),
        ("3. Action Learning Flow :-", flow),
        (
            f"3.1. Listing of own worksite KOMARIGOTO ({len(challenges)})",
            "\n".join(
                f"#{i+1} [P{c.get('priority', i+1)}] {c.get('challenge', '')} ({c.get('impact', '')})"
                for i, c in enumerate(challenges[:4])
            ) or "No challenges listed"
        ),
        (
            "3.2. Worksite observation (by 21 KVP Sheet)",
            f"Active KVP Viewpoints ({len(all_kvps)}/21): " + (", ".join(f"#{k}" for k in all_kvps) or "None selected")
        ),
        (
            "3.3. Applying TPS on KOMARIGOTO",
            "\n".join(
                f"#{i+1}: {c.get('countermeasure', '')}"
                for i, c in enumerate(challenges[:4])
            ) or "-"
        ),
        (
            f"3.4. Probable countermeasures & feasibility ({len(feasible_rows)}/{len(challenges)})",
            "\n".join(
                f"#{i+1}: {'Feasible' if (c.get('feasible_p') or c.get('feasible_o')) else 'Not Feasible'} - {c.get('countermeasure', '')}"
                for i, c in enumerate(challenges[:4])
            ) or "-"
        ),
        (
            "3.5. Impact listing & implementation plan",
            "\n".join(
                f"P{c.get('cm_priority', 1)}: {c.get('cm_impact', '')} ["
                + ", ".join(lbl for wk, lbl in WEEKS if (c.get("timeline") or {}).get(wk))
                + "]"
                for c in feasible_rows[:4]
            ) or "-"
        ),
        (
            "3.6. Own outlook after implementation",
            "\n".join(
                f"L{i+1}: {r.get('learning', '')}"
                for i, r in enumerate(outlook_impl[:3])
            ) or "-"
        ),
        ("3.7. TPS Skill Demonstration in two Internal Jishukens", eval_37),
        ("3.8. Jishuken reporting (observation by Master Trainer)", f"{eval_38}\n3M Eval: {eval_3m}"),
        ("3.9. Overall Performance evaluation (Master Trainer)", f"{eval_39}\n21 KVP: {eval_kvp}"),
    ]

    col_w = 4.14
    row_h = 1.47
    sp_id = 10
    for idx, (box_title, box_body) in enumerate(grid_items):
        r = idx // 3
        c = idx % 3
        bx = 0.3 + c * (col_w + 0.15)
        by = 0.78 + r * (row_h + 0.10)
        s1_boxes.append(_textbox(
            sp_id, bx, by, col_w, row_h,
            [(box_title, 9.5, True, "006BB6"), (box_body[:240], 8.5, False, "14243A")],
            fill_hex="FFFFFF", border_hex="CBD5E1"
        ))
        sp_id += 1
    slides_xml.append(_wrap_slide(s1_boxes, "TPS Action Learning Presentation : Board Layout", footer))

    # ------------------------------------------------------------------
    # SLIDE 2: 1. Training Details, 2. Classroom Summary & 3. Flow
    # ------------------------------------------------------------------
    s2_boxes = [
        _textbox(10, 0.3, 0.85, 4.1, 6.0, [
            ("1. Training Details", 12, True, "006BB6"),
            (f"Associate: {assoc}", 10.5, True, "14243A"),
            (f"Program / Batch: {batch}", 10, False, "14243A"),
            (f"Trainer / Mentor: {trainer}", 10, False, "14243A"),
            (f"Revision: {revision}", 10, False, "64748B"),
        ], fill_hex="FFFFFF", border_hex="CBD5E1"),
        _textbox(11, 4.55, 0.85, 4.1, 6.0, [
            ("2. Classroom Learning Summary", 12, True, "006BB6"),
            (classroom, 10, False, "14243A"),
        ], fill_hex="FFFFFF", border_hex="CBD5E1"),
        _textbox(12, 8.8, 0.85, 4.2, 6.0, [
            ("3. Action Learning Flow", 12, True, "006BB6"),
            (flow, 10, False, "14243A"),
        ], fill_hex="FFFFFF", border_hex="CBD5E1"),
    ]
    slides_xml.append(_wrap_slide(s2_boxes, "1. Training Details, 2. Classroom Summary & 3. Action Learning Flow", footer))

    # ------------------------------------------------------------------
    # SLIDE 3: 3.1. Listing of Own Worksite KOMARIGOTO (Challenges)
    # ------------------------------------------------------------------
    t31_rows = [["Sno", "Worksite Challenges", "S/E/Q/P/C", "Current Condition (Target & Actual)", "Impact", "Prio"]]
    for i, c in enumerate(challenges[:10]):
        cats = "/".join(k for k in ("S", "E", "Q", "P", "C") if (c.get("cat") or {}).get(k)) or "-"
        cond = f"{c.get('target', '')}\n{c.get('actual', '')}".strip()
        t31_rows.append([str(i + 1), c.get("challenge", ""), cats, cond, c.get("impact", ""), str(c.get("priority", i + 1))])
    if len(t31_rows) == 1:
        t31_rows.append(["1", "No challenges entered yet", "-", "-", "-", "-"])
    s3_tbl = _table_shape(10, 0.3, 0.88, 12.73, 5.9, [0.55, 3.6, 1.0, 3.4, 3.38, 0.8], t31_rows)
    slides_xml.append(_wrap_slide([s3_tbl], "3.1. Listing of Own Worksite KOMARIGOTO (Challenges)", footer))

    # ------------------------------------------------------------------
    # SLIDE 4: 3.2 (21 KVP) & 3.3 Applying TPS on KOMARIGOTO
    # ------------------------------------------------------------------
    t33_rows = [["Sno", "Challenge (from 3.1)", "21 KVP", "Probable Countermeasures", "P / O", "If Not Feasible, Why?"]]
    for i, c in enumerate(challenges[:10]):
        kvp_str = ", ".join(f"#{k}" for k in (c.get("kvps") or [])) or "-"
        po = "/".join(lbl for flag, lbl in ((c.get("feasible_p"), "P"), (c.get("feasible_o"), "O")) if flag) or "Not Feasible"
        t33_rows.append([str(i + 1), c.get("challenge", ""), kvp_str, c.get("countermeasure", ""), po, c.get("unfeasible_reason", "") or "-"])
    if len(t33_rows) == 1:
        t33_rows.append(["1", "-", "-", "-", "-", "-"])
    s4_tbl = _table_shape(10, 0.3, 0.88, 12.73, 5.9, [0.55, 2.7, 1.5, 3.6, 1.1, 3.28], t33_rows)
    slides_xml.append(_wrap_slide([s4_tbl], "3.2 Worksite Observation (21 KVP) & 3.3 Countermeasures + Feasibility", footer))

    # ------------------------------------------------------------------
    # SLIDE 5: 3.4 & 3.5 Countermeasure Impact & Implementation Plan
    # ------------------------------------------------------------------
    t35_rows = [["Sno", "Feasible Countermeasure", "Impact", "Prio"] + [lbl for _, lbl in WEEKS] + ["Remarks"]]
    for i, c in enumerate(feasible_rows[:10]):
        tl = c.get("timeline") or {}
        wk_cells = [("■", "006BB6", "FFFFFF", True) if tl.get(wk) else "" for wk, _ in WEEKS]
        t35_rows.append([str(i + 1), c.get("countermeasure", ""), c.get("cm_impact", ""), str(c.get("cm_priority", 1))] + wk_cells + [c.get("remarks", "")])
    if len(t35_rows) == 1:
        t35_rows.append(["1", "No feasible countermeasures marked", "-", "-"] + [""] * len(WEEKS) + ["-"])
    s5_cols = [0.45, 2.95, 2.1, 0.5] + [0.51] * 10 + [1.63]
    s5_tbl = _table_shape(10, 0.3, 0.88, 12.73, 5.9, s5_cols, t35_rows)
    slides_xml.append(_wrap_slide([s5_tbl], "3.4 & 3.5. Countermeasure Impact & N+1 to N+3 Implementation Plan", footer))

    # ------------------------------------------------------------------
    # SLIDE 6: 3.6 & 7 Own Outlook
    # ------------------------------------------------------------------
    t36_rows = [["Sno", "3.6 Own Outlook After Implementation — Learnings", "Revised Daily Worksite Observation"]]
    for i, r in enumerate(outlook_impl[:8]):
        t36_rows.append([str(i + 1), r.get("learning", ""), r.get("observation", "")])
    if len(t36_rows) == 1:
        t36_rows.append(["1", "-", "-"])

    t7_rows = [["Sno", "7. Own Outlook After Jishuken-2 — Learnings", "Revised Daily Worksite Observation"]]
    for i, r in enumerate(outlook_j2[:8]):
        t7_rows.append([str(i + 1), r.get("learning", ""), r.get("observation", "")])
    if len(t7_rows) == 1:
        t7_rows.append(["1", "-", "-"])

    s6_t1 = _table_shape(10, 0.3, 0.88, 12.73, 2.85, [0.55, 6.09, 6.09], t36_rows)
    s6_t2 = _table_shape(11, 0.3, 3.92, 12.73, 2.85, [0.55, 6.09, 6.09], t7_rows)
    slides_xml.append(_wrap_slide([s6_t1, s6_t2], "3.6. Own Outlook After Implementation & 7. After Jishuken-2", footer))

    # ------------------------------------------------------------------
    # SLIDE 7: 5 & 3.7-3.9 Master Trainer & Jishuken Evaluation
    # ------------------------------------------------------------------
    s7_boxes = [
        _textbox(10, 0.3, 0.88, 6.2, 5.9, [
            ("5. Phase-1 Evaluation by Master Trainer", 13, True, "006BB6"),
            ("3M's Identification (Muda / Mura / Muri):", 10.5, True, "14243A"),
            (eval_3m, 10, False, "14243A"),
            ("", 6, False, "14243A"),
            ("Usage of 21 KVP:", 10.5, True, "14243A"),
            (eval_kvp, 10, False, "14243A"),
        ], fill_hex="FFFFFF", border_hex="CBD5E1"),
        _textbox(11, 6.75, 0.88, 6.28, 5.9, [
            ("3.7 - 3.9 Jishuken & Overall Evaluation", 13, True, "006BB6"),
            ("3.7. TPS Skill Demonstration in two Internal Jishukens:", 10.5, True, "14243A"),
            (eval_37, 10, False, "14243A"),
            ("", 6, False, "14243A"),
            ("3.8. Jishuken reporting (observation by Master Trainer):", 10.5, True, "14243A"),
            (eval_38, 10, False, "14243A"),
            ("", 6, False, "14243A"),
            ("3.9. Overall Performance evaluation (by Master Trainer):", 10.5, True, "14243A"),
            (eval_39, 10, True, "009D91"),
        ], fill_hex="FFFFFF", border_hex="CBD5E1"),
    ]
    slides_xml.append(_wrap_slide(s7_boxes, "5. Phase-1 & 3.7-3.9 Jishuken Master Trainer Evaluation", footer))

    # Build OOXML Zip Archive
    slide_count = len(slides_xml)
    slide_overrides = "\n".join(
        f'<Override PartName="/ppt/slides/slide{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        for i in range(1, slide_count + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        f'{slide_overrides}'
        '</Types>'
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    )

    sld_id_list = "".join(
        f'<p:sldId id="{255 + i}" r:id="rId{i + 1}"/>'
        for i in range(1, slide_count + 1)
    )
    presentation_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'<p:sldIdLst>{sld_id_list}</p:sldIdLst>'
        f'<p:sldSz cx="{W_EMU}" cy="{H_EMU}" type="custom"/>'
        '<p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>'
    )

    sld_rels_xml = "".join(
        f'<Relationship Id="rId{i + 1}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide{i}.xml"/>'
        for i in range(1, slide_count + 1)
    )
    presentation_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="slideMasters/slideMaster1.xml"/>'
        f'{sld_rels_xml}'
        '</Relationships>'
    )

    slide_master_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:cSld><p:bg><p:bgRef idx="1001"><a:schemeClr val="bg1"/></p:bgRef></p:bg><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld>'
        '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
        '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
        '</p:sldMaster>'
    )
    slide_master_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme" Target="../theme/theme1.xml"/>'
        '</Relationships>'
    )

    slide_layout_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank">'
        '<p:cSld name="Blank"><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/><a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '</p:spTree></p:cSld>'
        '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr>'
        '</p:sldLayout>'
    )
    slide_layout_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster" Target="../slideMasters/slideMaster1.xml"/>'
        '</Relationships>'
    )

    theme_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="TIEI">'
        '<a:themeElements>'
        '<a:clrScheme name="TIEI">'
        '<a:dk1><a:srgbClr val="14243A"/></a:dk1><a:lt1><a:srgbClr val="F4F7FA"/></a:lt1>'
        '<a:dk2><a:srgbClr val="123D65"/></a:dk2><a:lt2><a:srgbClr val="FFFFFF"/></a:lt2>'
        '<a:accent1><a:srgbClr val="006BB6"/></a:accent1><a:accent2><a:srgbClr val="009D91"/></a:accent2>'
        '<a:accent3><a:srgbClr val="F58220"/></a:accent3><a:accent4><a:srgbClr val="10B981"/></a:accent4>'
        '<a:accent5><a:srgbClr val="64748B"/></a:accent5><a:accent6><a:srgbClr val="092746"/></a:accent6>'
        '<a:hlink><a:srgbClr val="006BB6"/></a:hlink><a:folHlink><a:srgbClr val="64748B"/></a:folHlink>'
        '</a:clrScheme>'
        '<a:fontScheme name="Office">'
        '<a:majorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:majorFont>'
        '<a:minorFont><a:latin typeface="Calibri"/><a:ea typeface=""/><a:cs typeface=""/></a:minorFont>'
        '</a:fontScheme>'
        '<a:fmtScheme name="Office"><a:fillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
        '<a:lnStyleLst><a:ln w="9525"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="19050"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln><a:ln w="28575"><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
        '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
        '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
        '</a:fmtScheme>'
        '</a:themeElements></a:theme>'
    )

    slide_rels_common = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout" Target="../slideLayouts/slideLayout1.xml"/>'
        '</Relationships>'
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("ppt/presentation.xml", presentation_xml)
        zf.writestr("ppt/_rels/presentation.xml.rels", presentation_rels)
        zf.writestr("ppt/slideMasters/slideMaster1.xml", slide_master_xml)
        zf.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", slide_master_rels)
        zf.writestr("ppt/slideLayouts/slideLayout1.xml", slide_layout_xml)
        zf.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", slide_layout_rels)
        zf.writestr("ppt/theme/theme1.xml", theme_xml)
        for idx, s_xml in enumerate(slides_xml, start=1):
            zf.writestr(f"ppt/slides/slide{idx}.xml", s_xml)
            zf.writestr(f"ppt/slides/_rels/slide{idx}.xml.rels", slide_rels_common)
    buf.seek(0)
    return buf.getvalue()
