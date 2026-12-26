"""
TIEI TPS Competency Portal — Automated PDF Progress Digest Email Service
Sends periodic 2-page PDF reports as email attachments (no inline report tables):
- Monthly (1st working day of each month, Mon–Fri): Managers (role='Manager' only) + TPS Coordinator / Trainer
- Bi-Weekly (every 2 weeks: 1st & 15th): Group Leaders (role='GL')

PDF Structure:
- Page 1: TPS Basics (AE & TL) — 3 KPI Cards (Training Completed, Certified, Cumulative Completed) + Detail Tables
- Page 2: TPS Advance (GL, AM & DM) — Same 3 KPI Cards + Detail Tables + Upcoming Current-Month Training KPI Card
"""

from datetime import date, datetime, timedelta
from email.message import EmailMessage

try:
    import config
    from core import (
        TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
        is_tps_admin_user, is_emp_basic_certified, is_emp_advance_certified,
        get_subordinate_emp_nos, sync_completed_training_stages
    )
    from mailer import is_smtp_configured, _open_smtp_connection, _insert_email_log
    from digest_pdf import build_progress_digest_pdf_bytes
except ImportError:
    from . import config
    from .core import (
        TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
        is_tps_admin_user, is_emp_basic_certified, is_emp_advance_certified,
        get_subordinate_emp_nos, sync_completed_training_stages
    )
    from .mailer import is_smtp_configured, _open_smtp_connection, _insert_email_log
    from .digest_pdf import build_progress_digest_pdf_bytes


def _parse_date_yyyy_mm_dd(raw):
    s = str(raw or "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%Y/%m/%d", "%d-%b-%Y"):
        try:
            return datetime.strptime(s[:11].strip(), fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(s[:10], fmt).strftime("%Y-%m-%d")
        except ValueError:
            pass
    return None


def _first_working_day_of_month(year, month):
    """Returns the first Monday–Friday date of (year, month)."""
    d = date(year, month, 1)
    while d.weekday() >= 5:  # 5=Saturday, 6=Sunday
        d += timedelta(days=1)
    return d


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
    Returns due schedule windows:
    - Monthly (Managers & TPS Coordinator/Trainer): triggers on the 1st working day (Mon–Fri)
      of the month (+2-day catch-up window, deduplicated via digest_dispatches).
    - Bi-Weekly (GL Level): triggers on days 1-2 (15th..end of prior month) and 15-16 (1st..14th current month).
    """
    now_dt = now or datetime.now()
    today_d = now_dt.date() if isinstance(now_dt, datetime) else now_dt
    day = today_d.day
    windows = []

    p_start, p_end, p_ym, p_lbl = _prev_month_bounds(now_dt)
    first_wd = _first_working_day_of_month(today_d.year, today_d.month)

    if first_wd <= today_d <= first_wd + timedelta(days=2) and today_d.weekday() < 5:
        windows.append({
            "scope": "monthly",
            "period_key": f"MONTHLY:{p_ym}",
            "period_label": p_lbl,
            "start_date": p_start,
            "end_date": p_end,
            "cadence_label": "Monthly Competency Progress Report",
        })

    if 1 <= day <= 2:
        h2_start = f"{p_ym}-15"
        windows.append({
            "scope": "gl_biweekly",
            "period_key": f"BIWEEKLY:{p_ym}-H2",
            "period_label": f"15 {p_lbl} – {p_end[-2:]} {p_lbl}",
            "start_date": h2_start,
            "end_date": p_end,
            "cadence_label": "Bi-Weekly Team Progress Report",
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
            "cadence_label": "Bi-Weekly Team Progress Report",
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


def collect_period_progress(conn, scoped_emp_ids, scoped_emp_nos, start_date, end_date, allow_month_fallback=True, ref_now=None):
    """
    Collects TPS Basics (AE/TL) & TPS Advance (GL/AM/DM) data for the PDF report:
      - Training completed in [start_date, end_date] (last month)
      - Certified in [start_date, end_date] (last month)
      - Cumulative training completed till today (includes certified)
      - Upcoming scheduled training in current month (ref_now's month)
    """
    cursor = conn.cursor()
    sync_completed_training_stages(conn)
    now_dt = ref_now or datetime.now()
    cur_ym = now_dt.strftime("%Y-%m")
    cur_month_label = now_dt.strftime("%b %Y")
    today_str = now_dt.strftime("%Y-%m-%d")

    def _empty_track():
        return {"training_completed": [], "certified": [], "cumulative_trained": 0}

    if not scoped_emp_ids and not scoped_emp_nos:
        return {
            "basics": _empty_track(),
            "advance": _empty_track(),
            "upcoming": {"total": 0, "basics_count": 0, "advance_count": 0, "batches": []},
            "current_month_label": cur_month_label,
            "total_events": 0,
        }

    emp_rows = [dict(r) for r in cursor.execute(
        """SELECT id, emp_no, name, working_area, hierarchy_role,
                  COALESCE(current_level, 1) AS current_level,
                  COALESCE(practitioner_certified, 0) AS practitioner_certified,
                  COALESCE(champion_certified, 0) AS champion_certified,
                  COALESCE(tps_basic_certified, 0) AS tps_basic_certified,
                  COALESCE(tps_advance_certified, 0) AS tps_advance_certified
           FROM employees"""
    ).fetchall()]

    emp_by_id = {}
    emp_by_no = {}
    for ed in emp_rows:
        emp_by_id[ed["id"]] = ed
        eno = str(ed.get("emp_no") or "").strip().upper()
        if eno:
            emp_by_no[eno] = ed
            if eno.isdigit():
                emp_by_no.setdefault(eno.lstrip("0") or "0", ed)
                emp_by_no.setdefault(eno.zfill(5), ed)

    id_set = set(scoped_emp_ids or [])
    no_set = set()
    for n in (scoped_emp_nos or []):
        nu = str(n or "").strip().upper()
        if nu:
            no_set.add(nu)
            if nu.isdigit():
                no_set.add(nu.lstrip("0") or "0")
                no_set.add(nu.zfill(5))

    def _resolve_emp(eid, eno_raw):
        eno_u = str(eno_raw or "").strip().upper()
        if eid in emp_by_id:
            return emp_by_id[eid]
        if eno_u in emp_by_no:
            return emp_by_no[eno_u]
        if eno_u.isdigit():
            return emp_by_no.get(eno_u.zfill(5)) or emp_by_no.get(eno_u.lstrip("0") or "0")
        return None

    # Fetch all batch enrollments + training batch metadata
    be_rows = [dict(r) for r in cursor.execute(
        """SELECT be.emp_id, UPPER(COALESCE(be.emp_no, '')) AS emp_no, be.emp_name,
                  be.working_area, COALESCE(be.category, tb.category, '') AS category,
                  COALESCE(be.completion_status, '') AS completion_status,
                  tb.batch_code, tb.batch_name, tb.start_date, tb.end_date,
                  COALESCE(tb.status, '') AS batch_status
           FROM batch_enrollments be
           LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)"""
    ).fetchall()]

    basic_trn_period, adv_trn_period = [], []
    seen_trn_b, seen_trn_a = set(), set()
    cum_basic_nos, cum_adv_nos = set(), set()

    upcoming_basic_nos, upcoming_adv_nos = set(), set()
    upcoming_batches_map = {}

    for bd in be_rows:
        emp_ref = _resolve_emp(bd.get("emp_id"), bd.get("emp_no"))
        eid = emp_ref["id"] if emp_ref else bd.get("emp_id")
        eno = str((emp_ref or {}).get("emp_no") or bd.get("emp_no") or "").strip().upper()
        if (eid not in id_set) and (eno not in no_set):
            continue
        cst = bd["completion_status"].strip().lower()
        if cst in ("dropped", "cancelled"):
            continue
        role = (emp_ref or {}).get("hierarchy_role") or ""
        is_adv = (role in TPS_ADVANCE_ROLES) or (bd.get("category") == "TPS Advance" and role not in TPS_BASIC_ROLES)
        if not is_adv and role not in TPS_BASIC_ROLES:
            continue

        eff_start = _parse_date_yyyy_mm_dd(bd.get("start_date") or bd.get("end_date"))
        eff_end = _parse_date_yyyy_mm_dd(bd.get("end_date") or bd.get("start_date"))
        b_st = bd["batch_status"].strip().lower()
        is_done = (
            cst in ("training completed", "certified", "completed")
            or cst.startswith("stage ")
            or b_st == "completed"
            or (eff_end is not None and eff_end < today_str)
        )

        # Cumulative completed training till today
        if is_done and eno:
            if is_adv:
                cum_adv_nos.add(eno)
            else:
                cum_basic_nos.add(eno)

        # Completed training in last month [start_date, end_date]
        if is_done and eff_end and start_date <= eff_end <= end_date:
            dedup_k = (eno or str(eid), bd.get("batch_code") or "")
            item = {
                "emp_no": eno,
                "name": (emp_ref or {}).get("name") or bd.get("emp_name") or "Associate",
                "working_area": (emp_ref or {}).get("working_area") or bd.get("working_area") or "GD",
                "category": "TPS Advance" if is_adv else "TPS Basics",
                "batch_name": bd.get("batch_name") or bd.get("batch_code") or "Batch",
                "batch_code": bd.get("batch_code") or "",
                "end_date": eff_end,
            }
            if is_adv:
                if dedup_k not in seen_trn_a:
                    seen_trn_a.add(dedup_k)
                    adv_trn_period.append(item)
            else:
                if dedup_k not in seen_trn_b:
                    seen_trn_b.add(dedup_k)
                    basic_trn_period.append(item)

        # Upcoming / scheduled training in current month (YYYY-MM)
        in_cur_month = bool(
            (eff_start and eff_start[:7] == cur_ym)
            or (eff_end and eff_end[:7] == cur_ym)
        )
        if in_cur_month and b_st != "cancelled":
            if is_adv:
                upcoming_adv_nos.add(eno or str(eid))
            else:
                upcoming_basic_nos.add(eno or str(eid))
            bkey = bd.get("batch_code") or bd.get("batch_name") or "Scheduled Batch"
            bm = upcoming_batches_map.setdefault(bkey, {
                "batch_name": bd.get("batch_name") or bkey,
                "category": "TPS Advance" if is_adv else "TPS Basics",
                "start_date": eff_start or eff_end or cur_ym,
                "members": set(),
            })
            bm["members"].add(eno or str(eid))

    # Include certified associates in cumulative training completed count (consistent with main dashboard KPI cards)
    for ed in emp_rows:
        eno = str(ed.get("emp_no") or "").strip().upper()
        if (ed["id"] not in id_set) and (eno not in no_set):
            continue
        role = ed.get("hierarchy_role") or ""
        if role in TPS_BASIC_ROLES and is_emp_basic_certified(ed):
            cum_basic_nos.add(eno)
        elif role in TPS_ADVANCE_ROLES and is_emp_advance_certified(ed):
            cum_adv_nos.add(eno)

    # Certifications issued during [start_date, end_date] split into Basics vs Advance
    basic_certs, adv_certs = [], []
    cert_rows = [dict(r) for r in cursor.execute(
        "SELECT emp_id, emp_name, cert_no, level_name, issue_date FROM certifications ORDER BY id DESC"
    ).fetchall()]
    for cd in cert_rows:
        emp_ref = _resolve_emp(cd.get("emp_id"), "")
        if not emp_ref:
            continue
        eid = emp_ref["id"]
        eno = str(emp_ref.get("emp_no") or "").strip().upper()
        if (eid not in id_set) and (eno not in no_set):
            continue
        iss_date = _parse_date_yyyy_mm_dd(cd.get("issue_date"))
        if not iss_date or not (start_date <= iss_date <= end_date):
            continue
        role = emp_ref.get("hierarchy_role") or ""
        lvl_txt = str(cd.get("level_name") or "")
        is_adv = (role in TPS_ADVANCE_ROLES) or ("advance" in lvl_txt.lower() and role not in TPS_BASIC_ROLES)
        entry = {
            "emp_no": eno,
            "name": emp_ref.get("name") or cd.get("emp_name") or "Associate",
            "working_area": emp_ref.get("working_area") or "GD",
            "level_name": lvl_txt or ("TPS Advance" if is_adv else "TPS Basics"),
            "cert_no": cd.get("cert_no") or "-",
            "issue_date": iss_date,
        }
        if is_adv:
            adv_certs.append(entry)
        else:
            basic_certs.append(entry)

    upcoming_batches_list = sorted(
        [
            {"batch_name": v["batch_name"], "category": v["category"], "start_date": v["start_date"], "count": len(v["members"])}
            for v in upcoming_batches_map.values()
        ],
        key=lambda x: x["start_date"],
    )

    upcoming_total = len(upcoming_basic_nos | upcoming_adv_nos)
    total_events = len(basic_trn_period) + len(basic_certs) + len(adv_trn_period) + len(adv_certs) + upcoming_total

    return {
        "basics": {
            "training_completed": sorted(basic_trn_period, key=lambda x: (x["end_date"], x["name"])),
            "certified": sorted(basic_certs, key=lambda x: (x["issue_date"], x["name"])),
            "cumulative_trained": len(cum_basic_nos),
        },
        "advance": {
            "training_completed": sorted(adv_trn_period, key=lambda x: (x["end_date"], x["name"])),
            "certified": sorted(adv_certs, key=lambda x: (x["issue_date"], x["name"])),
            "cumulative_trained": len(cum_adv_nos),
        },
        "upcoming": {
            "total": upcoming_total,
            "basics_count": len(upcoming_basic_nos),
            "advance_count": len(upcoming_adv_nos),
            "batches": upcoming_batches_list,
        },
        "current_month_label": cur_month_label,
        "total_events": total_events,
    }


def build_progress_digest_email(recipient, digest_meta, progress):
    """Builds concise cover email subject, short plain-text body, and attached 2-page PDF filename & bytes."""
    r_name = (recipient.get("name") or "Manager").strip()
    r_role = (recipient.get("hierarchy_role") or "").strip()
    period_label = digest_meta.get("period_label") or ""
    cadence_label = digest_meta.get("cadence_label") or "Monthly Competency Progress Report"
    safe_period = "".join(ch if ch.isalnum() else "_" for ch in period_label).strip("_") or "Report"
    safe_eno = "".join(ch for ch in str(recipient.get("emp_no") or "") if ch.isalnum()) or "Team"
    pdf_filename = f"TIEI_TPS_Report_{safe_period}_{safe_eno}.pdf"

    subject = f"[TIEI TPS] {cadence_label} — {period_label}"
    plain_body = (
        f"Dear {r_name} ({r_role}),\n\n"
        f"Please find attached the {cadence_label} PDF for {period_label} "
        f"(covering TPS Basics & TPS Advance summaries, plus upcoming training scheduled for {progress.get('current_month_label')}).\n\n"
        f"Regards,\nTIEI TPS Coordination Team"
    )
    pdf_bytes = build_progress_digest_pdf_bytes(recipient, digest_meta, progress)
    return subject, plain_body, pdf_filename, pdf_bytes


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

            subj, plain_body, pdf_filename, pdf_bytes = build_progress_digest_email(tgt, window_cfg, progress)
            summary_txt = (
                f"basics_trn={len(progress['basics']['training_completed'])}, basics_cert={len(progress['basics']['certified'])}, "
                f"adv_trn={len(progress['advance']['training_completed'])}, adv_cert={len(progress['advance']['certified'])}, "
                f"upcoming={progress['upcoming']['total']}"
            )

            if dry_run:
                if len(previews) < 5:
                    previews.append({
                        "emp_no": eno,
                        "name": tgt.get("name"),
                        "role": tgt.get("hierarchy_role"),
                        "email": email_addr,
                        "subject": subj,
                        "pdf_filename": pdf_filename,
                        "pdf_bytes": len(pdf_bytes),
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
            msg.add_attachment(pdf_bytes, maintype="application", subtype="pdf", filename=pdf_filename)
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
    """Background callback called periodically; dispatches due Monthly (1st working day) and GL Bi-Weekly PDF digests."""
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
