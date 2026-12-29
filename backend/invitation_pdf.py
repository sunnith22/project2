"""
Dynamic TPS Training Invitation PDF Generator
Uses the TIEI invitation poster template (`assets/tps_invitation_template.jpg`),
replaces the recipient name dynamically in bold red italic under "Dear,",
and updates Program Details (Date, Time, Location, Purpose) from the batch.
Uses ReportLab vector text overlay so typography is crisp on Windows & Linux.
"""

from datetime import datetime
from io import BytesIO
import os

from PIL import Image, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
TEMPLATE_PATH = os.path.join(BASE_DIR, "assets", "tps_invitation_template.jpg")

# Reference pixel coordinates on the 1288 x 2000 template
TEMPLATE_W = 1288
TEMPLATE_H = 2000

# Regions to cleanly cover with matched local background texture
NAME_PATCH = (275, 84, 965, 166)
DATE_PATCH = (196, 1070, 602, 1118)
TIME_PATCH = (798, 1070, 1168, 1118)
LOC_PATCH = (328, 1139, 602, 1186)
PURPOSE_PATCH = (824, 1138, 1172, 1188)


def _format_display_date(raw_date):
    s = str(raw_date or "").strip()
    if not s:
        return ""
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).strftime("%d/%m/%Y")
        except ValueError:
            pass
    return s


def _format_display_time(raw_time):
    s = str(raw_time or "").strip()
    if not s:
        return ""
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I:%M%p"):
        try:
            return datetime.strptime(s.upper(), fmt).strftime("%I:%M%p").lstrip("0")
        except ValueError:
            pass
    return s


def _clean_patch_box(img, box, sample_top_offset=4, sample_height=6, sample_from="top"):
    """
    Covers `box = (x1, y1, x2, y2)` with a vertically stretched & gently blurred
    strip sampled just above (or below) the box so the metallic grey texture stays seamless.
    """
    x1, y1, x2, y2 = box
    if sample_from == "bottom":
        sy1 = min(img.height - 2, y2 + sample_top_offset)
        sy2 = min(img.height, sy1 + sample_height)
    else:
        sy1 = max(0, y1 - sample_top_offset - sample_height)
        sy2 = max(sy1 + 1, y1 - sample_top_offset)
    strip = img.crop((x1, sy1, x2, sy2))
    patch = strip.resize((x2 - x1, y2 - y1), Image.Resampling.BILINEAR)
    patch = patch.filter(ImageFilter.GaussianBlur(radius=1.2))
    mask = Image.new("L", patch.size, 255)
    mask = mask.filter(ImageFilter.GaussianBlur(radius=2))
    img.paste(patch, (x1, y1), mask)


def _format_name_for_invite(raw_name):
    name = " ".join(str(raw_name or "Associate").strip().split())
    if not name:
        return "Associate"
    # Title-case all-caps plant names cleanly (e.g., "RAJESH KUMAR" -> "Rajesh Kumar")
    if name.isupper() and len(name) > 2:
        name = name.title()
    return name


def _fit_font_size(pdf_canvas, text, font_name, max_size, min_size, max_width):
    size = float(max_size)
    while size > min_size and pdf_canvas.stringWidth(text, font_name, size) > max_width:
        size -= 0.5
    return size


def build_invitation_pdf_bytes(employee_name, batch=None, session_info=None, template_path=None):
    """
    Returns raw PDF bytes for a personalized TPS Training Program invitation.
    """
    t_path = template_path or TEMPLATE_PATH
    if not os.path.exists(t_path):
        raise FileNotFoundError(f"Invitation template image not found at {t_path}")

    img = Image.open(t_path).convert("RGB")
    w, h = img.size

    # Scale boxes proportionally if template resolution ever changes
    sx = w / TEMPLATE_W
    sy = h / TEMPLATE_H

    def _scaled_box(b):
        return (int(b[0] * sx), int(b[1] * sy), int(b[2] * sx), int(b[3] * sy))

    batch = batch or {}
    session_info = session_info or {}

    disp_name = _format_name_for_invite(employee_name)

    # Resolve dynamic Program Details
    if session_info.get("session_date"):
        date_str = _format_display_date(session_info.get("session_date"))
        start_t = _format_display_time(session_info.get("start_time") or batch.get("start_time") or "09:00")
        end_t = _format_display_time(session_info.get("end_time") or batch.get("end_time") or "17:00")
    else:
        sd = _format_display_date(batch.get("start_date") or "")
        ed = _format_display_date(batch.get("end_date") or batch.get("start_date") or "")
        date_str = f"{sd} - {ed}" if (sd and ed and sd != ed) else (sd or ed)
        start_t = _format_display_time(batch.get("start_time") or "09:00")
        end_t = _format_display_time(batch.get("end_time") or "17:00")
    time_str = f"{start_t} to {end_t}" if (start_t and end_t) else (start_t or end_t)
    location_str = str(batch.get("venue") or "").strip()
    purpose_str = str(session_info.get("session_topic") or batch.get("category") or batch.get("module_name") or "").strip()

    # Always patch the dynamic name region; patch Program Details regions when batch data is provided
    _clean_patch_box(img, _scaled_box(NAME_PATCH), sample_top_offset=2, sample_height=6)
    if date_str:
        _clean_patch_box(img, _scaled_box(DATE_PATCH), sample_top_offset=4, sample_height=8)
    if time_str:
        _clean_patch_box(img, _scaled_box(TIME_PATCH), sample_top_offset=4, sample_height=8)
    if location_str:
        _clean_patch_box(img, _scaled_box(LOC_PATCH), sample_top_offset=2, sample_height=6, sample_from="bottom")
    if purpose_str:
        _clean_patch_box(img, _scaled_box(PURPOSE_PATCH), sample_top_offset=2, sample_height=6, sample_from="bottom")

    # Embed patched background into PDF
    bg_buf = BytesIO()
    img.save(bg_buf, format="JPEG", quality=92, optimize=True)
    bg_buf.seek(0)

    # PDF page matches template aspect ratio (portrait poster)
    page_w = 540.0
    page_h = page_w * (h / w)
    pdf_buf = BytesIO()
    c = canvas.Canvas(pdf_buf, pagesize=(page_w, page_h))
    c.setTitle(f"TPS Program Invitation - {disp_name}")
    c.setAuthor("TIEI TPS Competency Portal")
    c.drawImage(ImageReader(bg_buf), 0, 0, width=page_w, height=page_h)

    # Helper: convert template pixel coords (top-left origin) -> PDF points (bottom-left origin)
    px_x = page_w / TEMPLATE_W
    px_y = page_h / TEMPLATE_H

    def _y(top_px):
        return page_h - (top_px * px_y)

    # 1. Dynamic employee name centered under "Dear," in bold red italic
    name_font = "Helvetica-BoldOblique"
    name_size = _fit_font_size(c, disp_name, name_font, max_size=34, min_size=14, max_width=(670 * px_x))
    c.setFillColor(HexColor("#E10E0E"))
    c.setFont(name_font, name_size)
    c.drawCentredString(644 * px_x, _y(149), disp_name)

    # 2. Dynamic Program Details overlays (keeping original red icons & field labels intact)
    ink = HexColor("#1B202A")
    c.setFillColor(ink)

    if date_str:
        d_font = "Helvetica"
        d_size = _fit_font_size(c, date_str, d_font, max_size=15.5, min_size=9.5, max_width=392 * px_x)
        c.setFont(d_font, d_size)
        c.drawString(204 * px_x, _y(1105), date_str)

    if time_str:
        t_font = "Helvetica"
        t_size = _fit_font_size(c, time_str, t_font, max_size=15.5, min_size=9.5, max_width=345 * px_x)
        c.setFont(t_font, t_size)
        c.drawString(808 * px_x, _y(1105), time_str)

    if location_str:
        l_font = "Helvetica"
        l_size = _fit_font_size(c, location_str, l_font, max_size=15, min_size=8.5, max_width=258 * px_x)
        c.setFont(l_font, l_size)
        c.drawString(338 * px_x, _y(1174), location_str)

    if purpose_str:
        p_font = "Helvetica"
        p_size = _fit_font_size(c, purpose_str, p_font, max_size=15, min_size=8.5, max_width=332 * px_x)
        c.setFont(p_font, p_size)
        c.drawString(834 * px_x, _y(1174), purpose_str)

    c.showPage()
    c.save()
    return pdf_buf.getvalue()
