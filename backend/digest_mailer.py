"""
TIEI TPS Competency Portal — Automated Progress Digest Email Service
Sends periodic TPS progress summaries across all 15 stages + shop-floor Kaizens:
- Monthly (1st of each month): Managers (role='Manager' only) + TPS Coordinator / Trainer
- Bi-Weekly (every 2 weeks: 1st & 15th of each month): Group Leaders (role='GL')

Uses digest_dispatches for idempotent deduplication across restarts and reuses mailer SMTP settings.
"""

from calendar import monthrange
from datetime import datetime, timedelta
from email.message import EmailMessage
from html import escape

try:
    import config
    from core import (
        ADMIN_EMP_NOS, ADMIN_ROLES, TPS_ELIGIBLE_ROLES,
        APPROVED_KAIZEN_STATUSES, is_tps_admin_user,
        get_subordinate_emp_nos, sync_completed_training_stages
    )
    from mailer import is_smtp_configured, _open_smtp_connection, _insert_email_log
except ImportError:
    from . import config
    from .core import (
        ADMIN_EMP_NOS, ADMIN_ROLES, TPS_ELIGIBLE_ROLES,
        APPROVED_KAIZEN_STATUSES, is_tps_admin_user,
        get_subordinate_emp_nos, sync_completed_training_stages
    )
    from .mailer import is_smtp_configured, _open_smtp_connection, _insert_email_log


def _parse_date_yyyy_mm_dd(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    s10 = s[:10]
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s10, fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _month_year_in_range(month_year_str, start_date, end_date):
    s = str(month_year_str or "").strip()
    if not s:
        return False
    for fmt in ("%b %Y", "%B %Y", "%b-%Y", "%Y-%m", "%m/%Y", "%b-%y", "%b %y"):
        try:
            dt = datetime.strptime(s, fmt)
            m_start = dt.strftime("%Y-%m-01")
            last_day = monthrange(dt.year, dt.month)[1]
            m_end = dt.strftime(f"%Y-%m-{last_day:02d}")
            return not (m_end < start_date or m_start > end_date)
        except ValueError:
            pass
    return False


def _prev_month_bounds(ref_date):
    first_cur = ref_date.replace(day=1)
    prev_last = first_cur - timedelta(days=1)
    prev_first = prev_last.replace(day=1)
    return (
        prev_first.strftime("%Y-%m-%d"),
        prev_last.strftime("%Y-%m-%d"),
        prev_first.strftime("%Y-%m"),
        prev_first.strftime("%b %Y"),
    )


def get_due_digest_windows(now=None):
    """
    Returns due schedule windows for automatic execution:
    - Monthly Managers & Coordinator/Trainer: triggers on days 1-3 for the completed previous month.
    - Bi-Weekly GL Level: triggers on days 1-2 (15th..end of previous month) and days 15-16 (1st..14th of current month).
    """
    now_dt = now or datetime.now()
    day = now_dt.day
    windows = []

    p_start, p_end, p_ym, p_lbl = _prev_month_bounds(now_dt)

    if 1 <= day <= 3:
        windows.append({
            "scope": "monthly",
            "period_key": f"MONTHLY:{p_ym}",
            "period_label": p_lbl,
            "start_date": p_start,
            "end_date": p_end,
            "cadence_label": "Monthly Progress Summary",
        })

    if 1 <= day <= 2:
        h2_start = f"{p_ym}-15"
        windows.append({
            "scope": "gl_biweekly",
            "period_key": f"BIWEEKLY:{p_ym}-H2",
            "period_label": f"15 {p_lbl} – {p_end[-2:]} {p_lbl}",
            "start_date": h2_start,
            "end_date": p_end,
            "cadence_label": "Bi-Weekly Team Progress Update",
        })
    elif 15 <= day <= 16:
        c_ym = now_dt.strftime("%Y-%m")
        c_lbl = now_dt.strftime("%b %Y")
        windows.append({
            "scope": "gl_biweekly",
            "period_key": f"BIWEEKLY:{c_ym}-H1",
            "period_label": f"01 {c_lbl} – 14 {c_lbl}",
            "start_date": f"{c_ym}-01",
            "end_date": f"{c_ym}-14",
            "cadence_label": "Bi-Weekly Team Progress Update",
        })

    return windows


def _already_dispatched(cursor, digest_key):
    row = cursor.execute(
        "SELECT id FROM digest_dispatches WHERE digest_key = ? AND status IN ('SENT', 'SKIPPED_NO_ACTIVITY')",
        (digest_key,)
    ).fetchone()
    return row is not None


def _record_dispatch(conn, digest_key, digest_type, period_label, emp_no, email, status, summary=""):
    now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cursor = conn.cursor()
    existing = cursor.execute("SELECT id FROM digest_dispatches WHERE digest_key = ?", (digest_key,)).fetchone()
    if existing:
        row_id = existing["id"] if isinstance(existing, dict) else existing[0]
        cursor.execute(
            "UPDATE digest_dispatches SET status = ?, summary = ?, recipient_email = ?, created_at = ? WHERE id = ?",
            (status, summary[:500], email or "", now_iso, row_id)
        )
    else:
        cursor.execute(
            """INSERT INTO digest_dispatches (
                   digest_key, digest_type, period_label, recipient_emp_no,
                   recipient_email, status, summary, created_at
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (digest_key, digest_type, period_label, emp_no or "", email or "", status, summary[:500], now_iso)
        )


def collect_period_progress(conn, scoped_emp_ids, scoped_emp_nos, start_date, end_date, allow_month_fallback=True):
    """
    Collects all progress across Stages 1-15 + Certifications + Shop-Floor Kaizens
    within [start_date, end_date] for the given associate scope.
    """
    cursor = conn.cursor()
    sync_completed_training_stages(conn)

    if not scoped_emp_ids and not scoped_emp_nos:
        return {
            "training_completed": [],
            "stage_upgrades": [],
            "certifications": [],
            "kaizens": [],
            "total_kaizens_proposed": 0,
            "total_kaizens_approved": 0,
            "total_events": 0,
        }

    emp_rows = cursor.execute(
        "SELECT id, emp_no, name, working_area, hierarchy_role FROM employees"
    ).fetchall()
    emp_by_id = {}
    emp_by_no = {}
    for er in emp_rows:
        ed = dict(er)
        emp_by_id[ed["id"]] = ed
        eno = str(ed.get("emp_no") or "").strip().upper()
        if eno:
            emp_by_no[eno] = ed
            if eno.isdigit():
                emp_by_no.setdefault(eno.lstrip("0") or "0", ed)
                emp_by_no.setdefault(eno.zfill(5), ed)

    id_set = set(scoped_emp_ids or [])
    no_set = {str(n).strip().upper() for n in (scoped_emp_nos or []) if str(n).strip()}

    # 1. Stage 1 Training Completed via batches ending inside [start_date, end_date]
    training_completed = []
    seen_trn = set()
    be_rows = cursor.execute(
        """SELECT be.emp_id, UPPER(COALESCE(be.emp_no, '')) AS emp_no, be.emp_name,
                  be.working_area, be.category, COALESCE(be.completion_status, '') AS completion_status,
                  tb.batch_code, tb.batch_name, tb.start_date, tb.end_date, COALESCE(tb.status, '') AS batch_status
           FROM batch_enrollments be
           LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)"""
    ).fetchall()
    today_str = datetime.now().strftime("%Y-%m-%d")
    for br in be_rows:
        bd = dict(br)
        eid = bd.get("emp_id")
        eno = (bd.get("emp_no") or "").strip().upper()
        if (eid not in id_set) and (eno not in no_set):
            continue
        cst = bd["completion_status"].strip().lower()
        if cst in ("dropped", "cancelled"):
            continue
        eff_end = _parse_date_yyyy_mm_dd(bd.get("end_date") or bd.get("start_date"))
        if not eff_end or not (start_date <= eff_end <= end_date):
            continue
        if bd["batch_status"].strip().lower() != "completed" and eff_end > today_str and cst not in ("training completed", "certified", "completed"):
            continue
        dedup_k = (eno or str(eid), bd.get("batch_code") or "")
        if dedup_k in seen_trn:
            continue
        seen_trn.add(dedup_k)
        emp_ref = emp_by_id.get(eid) or emp_by_no.get(eno) or {}
        training_completed.append({
            "emp_no": emp_ref.get("emp_no") or eno,
            "name": emp_ref.get("name") or bd.get("emp_name") or "Associate",
            "working_area": emp_ref.get("working_area") or bd.get("working_area") or "GD",
            "category": bd.get("category") or "TPS Basics",
            "batch_name": bd.get("batch_name") or bd.get("batch_code") or "Batch",
            "batch_code": bd.get("batch_code") or "",
            "end_date": eff_end,
        })

    # 2. All Stage Progress Updates (Stages 1-15 uploaded with PDF proof in step_evidence)
    stage_upgrades = []
    ev_rows = cursor.execute(
        """SELECT emp_id, step_num, step_title, filename, uploaded_at, remarks
           FROM step_evidence
           ORDER BY uploaded_at DESC, id DESC"""
    ).fetchall()
    for evr in ev_rows:
        ev = dict(evr)
        eid = ev.get("emp_id")
        if eid not in id_set:
            continue
        up_date = _parse_date_yyyy_mm_dd(ev.get("uploaded_at"))
        if not up_date or not (start_date <= up_date <= end_date):
            continue
        emp_ref = emp_by_id.get(eid) or {}
        stage_upgrades.append({
            "emp_no": emp_ref.get("emp_no") or "",
            "name": emp_ref.get("name") or "Associate",
            "working_area": emp_ref.get("working_area") or "GD",
            "step_num": int(ev.get("step_num") or 0),
            "step_title": ev.get("step_title") or f"Stage {ev.get('step_num')}",
            "uploaded_date": up_date,
            "remarks": ev.get("remarks") or "",
        })

    # 3. Certifications Issued (Stage 8 Practitioner & Stage 15 Champion)
    certifications = []
    cert_rows = cursor.execute(
        "SELECT emp_id, emp_name, cert_no, level_name, issue_date, batch_code FROM certifications ORDER BY id DESC"
    ).fetchall()
    for cr in cert_rows:
        cd = dict(cr)
        eid = cd.get("emp_id")
        if eid not in id_set:
            continue
        iss_date = _parse_date_yyyy_mm_dd(cd.get("issue_date"))
        if not iss_date or not (start_date <= iss_date <= end_date):
            continue
        emp_ref = emp_by_id.get(eid) or {}
        certifications.append({
            "emp_no": emp_ref.get("emp_no") or "",
            "name": emp_ref.get("name") or cd.get("emp_name") or "Associate",
            "working_area": emp_ref.get("working_area") or "GD",
            "level_name": cd.get("level_name") or "TPS Certification",
            "cert_no": cd.get("cert_no") or "",
            "issue_date": iss_date,
        })

    # 4. Shop-Floor Kaizen Activity inside [start_date, end_date]
    kzn_agg = {}
    total_k_prop = 0
    total_k_app = 0
    approved_set = set(APPROVED_KAIZEN_STATUSES)
    k_rows = cursor.execute(
        """SELECT emp_id, UPPER(COALESCE(emp_no, '')) AS emp_no, emp_name,
                  COALESCE(department_name, line, 'GD') AS dept,
                  request_date, month_year, UPPER(COALESCE(status, '')) AS status,
                  COALESCE(points, 0) AS points
           FROM kaizen_requests"""
    ).fetchall()
    for kr in k_rows:
        kd = dict(kr)
        eid = kd.get("emp_id")
        eno = (kd.get("emp_no") or "").strip().upper()
        matched_emp = emp_by_id.get(eid) or emp_by_no.get(eno) or (emp_by_no.get(eno.zfill(5)) if eno.isdigit() else None)
        if not matched_emp:
            continue
        m_id = matched_emp.get("id")
        m_eno = str(matched_emp.get("emp_no") or "").strip().upper()
        if (m_id not in id_set) and (m_eno not in no_set):
            continue

        req_dt = _parse_date_yyyy_mm_dd(kd.get("request_date"))
        in_period = bool(req_dt and start_date <= req_dt <= end_date)
        if not in_period and allow_month_fallback and not req_dt:
            in_period = _month_year_in_range(kd.get("month_year"), start_date, end_date)
        if not in_period:
            continue

        total_k_prop += 1
        is_app = kd["status"] in approved_set
        if is_app:
            total_k_app += 1
        pts = int(kd.get("points") or 0)
        entry = kzn_agg.setdefault(m_eno or str(m_id), {
            "emp_no": matched_emp.get("emp_no") or eno,
            "name": matched_emp.get("name") or kd.get("emp_name") or "Associate",
            "working_area": matched_emp.get("working_area") or kd.get("dept") or "GD",
            "proposed": 0,
            "approved": 0,
            "points": 0,
        })
        entry["proposed"] += 1
        if is_app:
            entry["approved"] += 1
        entry["points"] += pts

    kaizen_list = sorted(kzn_agg.values(), key=lambda x: (x["points"], x["proposed"]), reverse=True)
    total_events = len(training_completed) + len(stage_upgrades) + len(certifications) + total_k_prop

    return {
        "training_completed": training_completed,
        "stage_upgrades": stage_upgrades,
        "certifications": certifications,
        "kaizens": kaizen_list,
        "total_kaizens_proposed": total_k_prop,
        "total_kaizens_approved": total_k_app,
        "total_events": total_events,
    }


def build_progress_digest_email(recipient, digest_meta, progress):
    """Formats Sample Email 1 style Plain-Text + HTML Progress Digest covering all 15 stages + Kaizens."""
    r_name = (recipient.get("name") or "Team Lead").strip()
    r_role = (recipient.get("hierarchy_role") or "").strip()
    is_admin_scope = bool(recipient.get("is_plant_wide"))
    period_label = digest_meta.get("period_label") or ""
    cadence_label = digest_meta.get("cadence_label") or "Competency Progress Summary"
    scope_txt = "across TIEI" if is_admin_scope else "for your team"

    trn = progress["training_completed"]
    stgs = progress["stage_upgrades"]
    certs = progress["certifications"]
    kzns = progress["kaizens"]
    k_prop = progress["total_kaizens_proposed"]
    k_app = progress["total_kaizens_approved"]

    subject = f"[TIEI TPS] {cadence_label} — {period_label}"

    lines = [
        f"Dear {r_name} ({r_role}),",
        "",
        f"Here is the TPS competency progress summary {scope_txt} during {period_label}:",
        "",
        "Summary Highlights:",
        f"- Training Completed : {len(trn)} associate(s)",
        f"- Stage Progressions : {len(stgs)} update(s) across TPS Stages 1-15",
        f"- Shop-Floor Kaizens : {k_prop} Kaizen(s) by {len(kzns)} associate(s) ({k_app} Approved)",
        f"- Certifications     : {len(certs)} associate(s)",
        "",
    ]

    if trn:
        lines.append(f"1) Training Completed ({len(trn)} Associates):")
        for x in trn[:40]:
            lines.append(f"- #{x['emp_no']} | {x['name']} | {x['working_area']} | {x['category']} ({x['batch_name']})")
        lines.append("")

    if stgs:
        lines.append(f"2) Stage Progress Updates ({len(stgs)} Updates across Stages 1-15):")
        for x in stgs[:40]:
            rem = f" ({x['remarks']})" if x.get("remarks") else ""
            lines.append(f"- #{x['emp_no']} | {x['name']} | {x['working_area']} | {x['step_title']} on {x['uploaded_date']}{rem}")
        lines.append("")

    if certs:
        lines.append(f"3) Certifications Issued ({len(certs)} Associates):")
        for x in certs[:40]:
            lines.append(f"- #{x['emp_no']} | {x['name']} | {x['working_area']} | {x['level_name']} ({x['cert_no']})")
        lines.append("")

    if kzns:
        lines.append(f"4) Shop-Floor Kaizen Activity ({len(kzns)} Associates):")
        for x in kzns[:40]:
            lines.append(f"- #{x['emp_no']} | {x['name']} | {x['working_area']} | {x['proposed']} Proposed / {x['approved']} Approved ({x['points']} pts)")
        lines.append("")

    if progress["total_events"] == 0:
        lines.append("No new progress entries were recorded during this window.")
        lines.append("")

    lines.extend(["Regards,", "TIEI TPS Competency Portal"])
    plain_body = "\n".join(lines)

    def _html_section(title, headers, rows_list):
        if not rows_list:
            return ""
        th_html = "".join(
            f'<th style="padding:7px 10px;text-align:left;background:#F1F5F9;border:1px solid #E2E8F0;font-size:12px;color:#14243A;">{escape(h)}</th>'
            for h in headers
        )
        body_html = "".join(
            "<tr>" + "".join(
                f'<td style="padding:6px 10px;border:1px solid #E2E8F0;font-size:12px;color:#334155;">{escape(str(c))}</td>'
                for c in row
            ) + "</tr>"
            for row in rows_list[:40]
        )
        return (
            f'<h4 style="margin:16px 0 6px;font-size:13px;color:#14243A;">{escape(title)}</h4>'
            f'<table style="width:100%;border-collapse:collapse;margin-bottom:8px;"><thead><tr>{th_html}</tr></thead><tbody>{body_html}</tbody></table>'
        )

    kpi_html = (
        '<table style="width:100%;border-collapse:collapse;margin-bottom:14px;"><tr>'
        f'<td style="padding:10px;border:1px solid #E2E8F0;background:#F8FAFC;text-align:center;"><div style="font-size:18px;font-weight:700;color:#006BB6;">{len(trn)}</div><div style="font-size:11px;color:#64748B;">Training Completed</div></td>'
        f'<td style="padding:10px;border:1px solid #E2E8F0;background:#F8FAFC;text-align:center;"><div style="font-size:18px;font-weight:700;color:#009D91;">{len(stgs)}</div><div style="font-size:11px;color:#64748B;">Stage Progressions</div></td>'
        f'<td style="padding:10px;border:1px solid #E2E8F0;background:#F8FAFC;text-align:center;"><div style="font-size:18px;font-weight:700;color:#F58220;">{k_prop} / {k_app}</div><div style="font-size:11px;color:#64748B;">Kaizens (Prop / Appvd)</div></td>'
        f'<td style="padding:10px;border:1px solid #E2E8F0;background:#F8FAFC;text-align:center;"><div style="font-size:18px;font-weight:700;color:#10B981;">{len(certs)}</div><div style="font-size:11px;color:#64748B;">Certified</div></td>'
        '</tr></table>'
    )

    sec_html = "".join([
        _html_section(f"1) Training Completed ({len(trn)})", ["Emp ID", "Associate", "Department", "Program / Batch"], [[f"#{x['emp_no']}", x['name'], x['working_area'], f"{x['category']} ({x['batch_name']})"] for x in trn]),
        _html_section(f"2) Stage Progress Updates Across Stages 1–15 ({len(stgs)})", ["Emp ID", "Associate", "Department", "Stage Updated", "Date"], [[f"#{x['emp_no']}", x['name'], x['working_area'], x['step_title'], x['uploaded_date']] for x in stgs]),
        _html_section(f"3) Certifications Issued ({len(certs)})", ["Emp ID", "Associate", "Department", "Level", "Cert No"], [[f"#{x['emp_no']}", x['name'], x['working_area'], x['level_name'], x['cert_no']] for x in certs]),
        _html_section(f"4) Shop-Floor Kaizen Activity ({len(kzns)} Associates)", ["Emp ID", "Associate", "Department", "Proposed / Approved", "Points"], [[f"#{x['emp_no']}", x['name'], x['working_area'], f"{x['proposed']} / {x['approved']}", x['points']] for x in kzns]),
    ])

    html_body = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:680px;margin:0 auto;color:#14243A;">'
        '<div style="background:#123D65;color:#FFFFFF;padding:14px 20px;border-radius:8px 8px 0 0;">'
        '<div style="font-size:15px;font-weight:700;">TIEI TPS COMPETENCY PORTAL</div>'
        f'<div style="font-size:12px;color:#CBD5E1;">{escape(cadence_label)} — {escape(period_label)}</div>'
        '</div>'
        '<div style="border:1px solid #E2E8F0;border-top:none;padding:20px;border-radius:0 0 8px 8px;background:#FFFFFF;">'
        f'<p style="margin:0 0 12px;">Dear <strong>{escape(r_name)}</strong> ({escape(r_role)}),</p>'
        f'<p style="margin:0 0 14px;color:#334155;">Here is the TPS competency progress summary {escape(scope_txt)} during <strong>{escape(period_label)}</strong>:</p>'
        f'{kpi_html}{sec_html}'
        '<p style="margin:14px 0 0;font-size:12px;color:#64748B;">Regards,<br><strong>TIEI TPS Coordination Team</strong></p>'
        '</div></div>'
    )
    return subject, plain_body, html_body


def _build_digest_targets(conn, scope):
    cursor = conn.cursor()
    all_emps = [dict(r) for r in cursor.execute(
        "SELECT id, emp_no, name, email, hierarchy_role, working_area FROM employees"
    ).fetchall()]

    eligible_emps = [e for e in all_emps if e.get("hierarchy_role") in TPS_ELIGIBLE_ROLES]
    all_elig_ids = {e["id"] for e in eligible_emps}
    all_elig_nos = {str(e["emp_no"]).strip().upper() for e in eligible_emps if e.get("emp_no")}
    emp_by_no = {str(e["emp_no"]).strip().upper(): e for e in all_emps if e.get("emp_no")}

    targets = []
    seen_emp_nos = set()

    if scope == "monthly":
        for e in all_emps:
            eno = str(e.get("emp_no") or "").strip().upper()
            role = e.get("hierarchy_role") or ""
            is_admin = is_tps_admin_user(role, eno)
            is_mgr = (role == "Manager")
            if not (is_admin or is_mgr) or not eno or eno in seen_emp_nos:
                continue
            seen_emp_nos.add(eno)
            if is_admin:
                targets.append({
                    **e,
                    "is_plant_wide": True,
                    "digest_type": "monthly_admin",
                    "scoped_ids": all_elig_ids,
                    "scoped_nos": all_elig_nos,
                })
            else:
                sub_nos = get_subordinate_emp_nos(cursor, e["emp_no"])
                s_nos = {str(x).strip().upper() for x in sub_nos}
                s_ids = {emp_by_no[n]["id"] for n in s_nos if n in emp_by_no and emp_by_no[n].get("hierarchy_role") in TPS_ELIGIBLE_ROLES}
                s_elig_nos = {n for n in s_nos if n in emp_by_no and emp_by_no[n].get("hierarchy_role") in TPS_ELIGIBLE_ROLES}
                targets.append({
                    **e,
                    "is_plant_wide": False,
                    "digest_type": "monthly_manager",
                    "scoped_ids": s_ids,
                    "scoped_nos": s_elig_nos,
                })
    elif scope == "gl_biweekly":
        for e in all_emps:
            eno = str(e.get("emp_no") or "").strip().upper()
            if (e.get("hierarchy_role") or "") != "GL" or not eno or eno in seen_emp_nos:
                continue
            seen_emp_nos.add(eno)
            sub_nos = get_subordinate_emp_nos(cursor, e["emp_no"])
            s_nos = {str(x).strip().upper() for x in sub_nos}
            s_ids = {emp_by_no[n]["id"] for n in s_nos if n in emp_by_no and emp_by_no[n].get("hierarchy_role") in TPS_ELIGIBLE_ROLES}
            s_elig_nos = {n for n in s_nos if n in emp_by_no and emp_by_no[n].get("hierarchy_role") in TPS_ELIGIBLE_ROLES}
            targets.append({
                **e,
                "is_plant_wide": False,
                "digest_type": "gl_biweekly",
                "scoped_ids": s_ids,
                "scoped_nos": s_elig_nos,
            })

    return targets


def dispatch_progress_digest(conn, window_cfg, dry_run=False, include_empty=False):
    """
    Runs one digest window (`monthly` or `gl_biweekly`) across all target recipients,
    deduplicating via digest_dispatches unless dry_run=True.
    """
    cursor = conn.cursor()
    scope = window_cfg["scope"]
    period_key = window_cfg["period_key"]
    period_label = window_cfg["period_label"]
    start_date = window_cfg["start_date"]
    end_date = window_cfg["end_date"]
    allow_month_fb = (scope == "monthly")

    targets = _build_digest_targets(conn, scope)
    sent_count = 0
    skipped_already = 0
    skipped_no_activity = 0
    skipped_no_email = 0
    failed_count = 0
    previews = []

    smtp_ready = is_smtp_configured()
    server = None
    if not dry_run and smtp_ready:
        try:
            server = _open_smtp_connection()
        except Exception as exc:
            err_msg = str(exc)
            return {
                "success": False,
                "scope": scope,
                "period_key": period_key,
                "error": err_msg,
                "message": f"SMTP connection failed ({err_msg}).",
            }

    from_header = f"{config.SMTP_FROM_NAME} <{config.SMTP_FROM_EMAIL}>"

    try:
        for tgt in targets:
            eno = str(tgt.get("emp_no") or "").strip().upper()
            email_addr = str(tgt.get("email") or "").strip()
            digest_key = f"{period_key}:{eno}"

            if not dry_run and _already_dispatched(cursor, digest_key):
                skipped_already += 1
                continue

            progress = collect_period_progress(
                conn,
                tgt["scoped_ids"],
                tgt["scoped_nos"],
                start_date,
                end_date,
                allow_month_fallback=allow_month_fb,
            )

            if progress["total_events"] == 0 and not include_empty:
                skipped_no_activity += 1
                if not dry_run:
                    _record_dispatch(conn, digest_key, tgt["digest_type"], period_label, eno, email_addr, "SKIPPED_NO_ACTIVITY", "0 progress events")
                continue

            if not email_addr or "@" not in email_addr:
                skipped_no_email += 1
                if not dry_run:
                    _record_dispatch(conn, digest_key, tgt["digest_type"], period_label, eno, "", "SKIPPED_NO_EMAIL", "Missing recipient email")
                continue

            subj, plain_body, html_body = build_progress_digest_email(tgt, window_cfg, progress)
            summary_txt = (
                f"training={len(progress['training_completed'])}, stages={len(progress['stage_upgrades'])}, "
                f"certs={len(progress['certifications'])}, kaizens={progress['total_kaizens_proposed']}"
            )

            if dry_run:
                if len(previews) < 5:
                    previews.append({
                        "emp_no": eno,
                        "name": tgt.get("name"),
                        "role": tgt.get("hierarchy_role"),
                        "email": email_addr,
                        "subject": subj,
                        "plain_body": plain_body,
                        "events": progress["total_events"],
                    })
                sent_count += 1
                continue

            if not smtp_ready:
                _insert_email_log(conn, period_key, eno, tgt.get("name"), email_addr, tgt["digest_type"], subj, "SMTP_NOT_CONFIGURED", "SMTP_HOST not set")
                failed_count += 1
                continue

            msg = EmailMessage()
            msg["Subject"] = subj
            msg["From"] = from_header
            msg["To"] = email_addr
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                server.send_message(msg)
                sent_count += 1
                _insert_email_log(conn, period_key, eno, tgt.get("name"), email_addr, tgt["digest_type"], subj, "SENT", summary_txt)
                _record_dispatch(conn, digest_key, tgt["digest_type"], period_label, eno, email_addr, "SENT", summary_txt)
            except Exception as send_err:
                failed_count += 1
                _insert_email_log(conn, period_key, eno, tgt.get("name"), email_addr, tgt["digest_type"], subj, "FAILED", str(send_err))
                _record_dispatch(conn, digest_key, tgt["digest_type"], period_label, eno, email_addr, "FAILED", str(send_err))
    finally:
        if server is not None:
            try:
                server.quit()
            except Exception:
                pass

    if not dry_run:
        conn.commit()

    return {
        "success": True,
        "dry_run": dry_run,
        "scope": scope,
        "period_key": period_key,
        "period_label": period_label,
        "start_date": start_date,
        "end_date": end_date,
        "targets_evaluated": len(targets),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "skipped_already": skipped_already,
        "skipped_no_activity": skipped_no_activity,
        "skipped_no_email": skipped_no_email,
        "previews": previews,
    }


def run_due_progress_digests(conn, now=None):
    """Background callback called periodically; dispatches due Monthly and GL Bi-Weekly progress digests."""
    if not getattr(config, "PROGRESS_DIGEST_ENABLED", True):
        return []
    windows = get_due_digest_windows(now=now)
    results = []
    for win in windows:
        res = dispatch_progress_digest(conn, win, dry_run=False, include_empty=False)
        results.append(res)
        if res.get("sent_count") or res.get("failed_count"):
            print(
                f"[TIEI PROGRESS DIGEST] {win['period_key']}: sent={res.get('sent_count', 0)}, "
                f"failed={res.get('failed_count', 0)}, skipped_empty={res.get('skipped_no_activity', 0)}"
            )
    return results
