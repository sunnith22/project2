"""
TIEI TPS Competency Portal Email Notification Utility
Sends HTML + plain-text SMTP notifications for training batch schedules and added sessions,
falling back to the employee's reporting boss email ID when the employee has no registered email,
and logs every notification attempt in the email_logs table (SQLite & PostgreSQL compatible).
"""

from datetime import datetime
from email.message import EmailMessage
from html import escape
import smtplib
import ssl

try:
    import config
    from invitation_pdf import build_invitation_pdf_bytes
except ImportError:
    from . import config
    from .invitation_pdf import build_invitation_pdf_bytes


def is_smtp_configured():
    return bool(getattr(config, "SMTP_ENABLED", True) and getattr(config, "SMTP_HOST", "").strip())


def _open_smtp_connection():
    host = config.SMTP_HOST.strip()
    port = int(getattr(config, "SMTP_PORT", 587) or 587)
    timeout = int(getattr(config, "SMTP_TIMEOUT", 15) or 15)
    use_ssl = bool(getattr(config, "SMTP_USE_SSL", False)) or port == 465
    use_tls = bool(getattr(config, "SMTP_USE_TLS", True)) and not use_ssl

    if use_ssl:
        ctx = ssl.create_default_context()
        server = smtplib.SMTP_SSL(host, port, timeout=timeout, context=ctx)
    else:
        server = smtplib.SMTP(host, port, timeout=timeout)
        server.ehlo()
        if use_tls:
            ctx = ssl.create_default_context()
            server.starttls(context=ctx)
            server.ehlo()

    if getattr(config, "SMTP_USER", "") and getattr(config, "SMTP_PASSWORD", ""):
        server.login(config.SMTP_USER, config.SMTP_PASSWORD)
    return server


def _lookup_employee_by_emp_no(cursor, emp_no):
    eno = str(emp_no or "").strip().upper()
    if not eno:
        return None
    candidates = [eno]
    if eno.isdigit():
        unpadded = eno.lstrip("0") or "0"
        padded = eno.zfill(5)
        for c in (unpadded, padded):
            if c not in candidates:
                candidates.append(c)
    ph = ",".join(["?"] * len(candidates))
    row = cursor.execute(
        f"SELECT id, emp_no, name, email, reports_to_emp_no FROM employees WHERE UPPER(emp_no) IN ({ph}) LIMIT 1",
        candidates,
    ).fetchone()
    return dict(row) if row else None


def _resolve_recipient_email(conn, member):
    """
    Resolves email recipient for a trainee:
      1) Registered email in `employees.email`
      2) Reporting boss's email via `reports_to_emp_no` if employee has no email
    Returns (email_addr, routed_via, boss_name).
    """
    direct_email = str(member.get("email") or "").strip()
    if direct_email and "@" in direct_email:
        return direct_email, "employee", ""

    cursor = conn.cursor()
    emp_row = _lookup_employee_by_emp_no(cursor, member.get("emp_no"))
    if emp_row:
        own_email = str(emp_row.get("email") or "").strip()
        if own_email and "@" in own_email:
            return own_email, "employee", ""

    if not getattr(config, "EMAIL_FALLBACK_TO_BOSS", True):
        return "", "none", ""

    visited = set()
    emp_no_u = str(member.get("emp_no") or "").strip().upper()
    if emp_no_u:
        visited.add(emp_no_u)

    cur_boss_no = str(
        (emp_row.get("reports_to_emp_no") if emp_row else None)
        or member.get("reports_to_emp_no")
        or ""
    ).strip().upper()

    while cur_boss_no and cur_boss_no not in visited:
        visited.add(cur_boss_no)
        boss = _lookup_employee_by_emp_no(cursor, cur_boss_no)
        if not boss:
            break
        b_email = str(boss.get("email") or "").strip()
        if b_email and "@" in b_email:
            return b_email, "boss", str(boss.get("name") or "Reporting Manager").strip()
        cur_boss_no = str(boss.get("reports_to_emp_no") or "").strip().upper()

    return "", "none", ""


def _insert_email_log(conn, batch_code, emp_no, emp_name, recipient_email, mail_type, subject, status, error_message=""):
    try:
        now_iso = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        conn.cursor().execute(
            """
            INSERT INTO email_logs (
                batch_code, emp_no, emp_name, recipient_email,
                mail_type, subject, status, error_message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                batch_code or "",
                emp_no or "",
                emp_name or "",
                recipient_email or "",
                mail_type or "",
                subject or "",
                status or "",
                (error_message or "")[:500],
                now_iso,
            ),
        )
    except Exception:
        pass


def _build_training_email(batch, member, mail_type="batch_scheduled", session_info=None, boss_name=""):
    emp_name = (member.get("name") or member.get("emp_name") or "Associate").strip()
    emp_no = (member.get("emp_no") or "").strip()
    batch_code = (batch.get("batch_code") or "").strip()
    batch_name = (batch.get("batch_name") or batch.get("level_name") or batch_code).strip()
    category = (batch.get("category") or "TPS Basics").strip()
    module_name = (batch.get("module_name") or batch_name).strip()
    start_date = (batch.get("start_date") or "-").strip()
    end_date = (batch.get("end_date") or start_date).strip()
    start_time = (batch.get("start_time") or "09:00").strip()
    end_time = (batch.get("end_time") or "17:00").strip()
    venue = (batch.get("venue") or "TBD").strip()
    trainer = (batch.get("trainer_name") or "TPS Trainer").strip()

    is_boss_routed = bool(boss_name)
    greeting_text = f"Dear {boss_name}," if is_boss_routed else f"Dear {emp_name} (#{emp_no}),"
    boss_note = (
        f"As {emp_name} (#{emp_no}) does not have a registered email ID, "
        f"this training notification is routed to you as their reporting boss. Please inform {emp_name}."
        if is_boss_routed
        else ""
    )

    if mail_type == "session_added" and session_info:
        s_date = (session_info.get("session_date") or "-").strip()
        s_start = (session_info.get("start_time") or start_time).strip()
        s_end = (session_info.get("end_time") or end_time).strip()
        s_topic = (session_info.get("session_topic") or module_name).strip()

        subject = f"[TIEI TPS] New Training Session Added: {batch_name} ({s_date})"
        intro = (
            f"A new training session has been added for {emp_name} (#{emp_no}) in {category} batch {batch_name} ({batch_code})."
            if is_boss_routed
            else f"A new training session has been added for your {category} batch {batch_name} ({batch_code})."
        )
        rows = [
            ("Trainee", f"{emp_name} (#{emp_no})"),
            ("Batch", f"{batch_name} ({batch_code})"),
            ("Category", category),
            ("Session Date", s_date),
            ("Session Timings", f"{s_start} - {s_end}"),
            ("Session Topic", s_topic),
            ("Overall Batch Dates", f"{start_date} to {end_date}"),
            ("Venue", venue),
            ("Trainer", trainer),
        ]
    else:
        subject = f"[TIEI TPS] Training Scheduled: {batch_name} ({start_date} to {end_date})"
        intro = (
            f"{emp_name} (#{emp_no}) has been scheduled for {category} training from {start_date} to {end_date}."
            if is_boss_routed
            else f"Your {category} training has been scheduled from {start_date} to {end_date}."
        )
        rows = [
            ("Trainee", f"{emp_name} (#{emp_no})"),
            ("Batch", f"{batch_name} ({batch_code})"),
            ("Category", category),
            ("Module / Topic", module_name),
            ("From Date", start_date),
            ("To Date", end_date),
            ("Timings", f"{start_time} - {end_time}"),
            ("Venue", venue),
            ("Trainer", trainer),
        ]

    text_lines = [greeting_text, ""]
    if boss_note:
        text_lines.extend([boss_note, ""])
    text_lines.extend([
        intro,
        "",
        *[f"- {k}: {v}" for k, v in rows],
        "",
        "Please make arrangements to attend all scheduled sessions on time.",
        "",
        "Regards,",
        "TIEI TPS Competency Portal",
    ])
    plain_body = "\n".join(text_lines)

    table_rows_html = "".join(
        f'<tr><td style="padding:7px 12px;border:1px solid #E2E8F0;font-weight:600;color:#14243A;background:#F8FAFC;width:165px;">{escape(k)}</td>'
        f'<td style="padding:7px 12px;border:1px solid #E2E8F0;color:#334155;">{escape(v)}</td></tr>'
        for k, v in rows
    )
    boss_banner_html = (
        f'<p style="margin:0 0 12px;padding:8px 12px;background:#FFF7ED;border:1px solid #FED7AA;border-radius:6px;font-size:12.5px;color:#9A3412;">{escape(boss_note)}</p>'
        if boss_note
        else ""
    )
    html_greeting = (
        f"Dear <strong>{escape(boss_name)}</strong>,"
        if is_boss_routed
        else f"Dear <strong>{escape(emp_name)}</strong> (#{escape(emp_no)}),"
    )
    html_body = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:600px;margin:0 auto;color:#14243A;">'
        '<div style="background:#123D65;color:#FFFFFF;padding:14px 20px;border-radius:8px 8px 0 0;">'
        '<div style="font-size:15px;font-weight:700;">TIEI TPS COMPETENCY PORTAL</div>'
        '<div style="font-size:12px;color:#CBD5E1;">Training Schedule Notification</div>'
        '</div>'
        '<div style="border:1px solid #E2E8F0;border-top:none;padding:20px;border-radius:0 0 8px 8px;background:#FFFFFF;">'
        f'<p style="margin:0 0 12px;">{html_greeting}</p>'
        f'{boss_banner_html}'
        f'<p style="margin:0 0 14px;color:#334155;">{escape(intro)}</p>'
        f'<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">{table_rows_html}</table>'
        '<p style="margin:0 0 12px;font-size:13px;color:#475569;">Please make arrangements to attend all scheduled sessions on time.</p>'
        '<p style="margin:0;font-size:12px;color:#64748B;">Regards,<br><strong>TIEI TPS Coordination Team</strong></p>'
        '</div></div>'
    )
    return subject, plain_body, html_body


def send_batch_schedule_emails(conn, batch, members, mail_type="batch_scheduled", session_info=None):
    """
    Sends training schedule or added-session emails to enrolled members' registered emails,
    falling back to their reporting boss's email if the employee has no registered email.
    """
    batch_code = (batch.get("batch_code") or "").strip()
    valid_targets = []
    skipped_no_email = 0
    boss_fallback_count = 0

    for m in members or []:
        md = dict(m) if not isinstance(m, dict) else m
        emp_no = str(md.get("emp_no") or "").strip()
        emp_name = str(md.get("name") or md.get("emp_name") or "Associate").strip()
        email_addr, routed_via, boss_name = _resolve_recipient_email(conn, md)
        if not email_addr:
            skipped_no_email += 1
            _insert_email_log(conn, batch_code, emp_no, emp_name, "", mail_type, "", "SKIPPED_NO_EMAIL", "No registered employee or reporting boss email")
            continue
        if routed_via == "boss":
            boss_fallback_count += 1
        valid_targets.append((md, email_addr, emp_no, emp_name, boss_name))

    if not valid_targets:
        conn.commit()
        return {
            "configured": is_smtp_configured(),
            "recipients_count": 0,
            "sent_count": 0,
            "failed_count": 0,
            "boss_fallback_count": 0,
            "skipped_no_email": skipped_no_email,
            "message": "Neither enrolled trainees nor their reporting bosses have valid email addresses on file.",
        }

    if not is_smtp_configured():
        for md, email_addr, emp_no, emp_name, boss_name in valid_targets:
            subj, _, _ = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info, boss_name=boss_name)
            _insert_email_log(
                conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj,
                "SMTP_NOT_CONFIGURED", "SMTP_HOST not set in backend/.env"
            )
        conn.commit()
        fb_txt = f" ({boss_fallback_count} routed via reporting boss)" if boss_fallback_count else ""
        return {
            "configured": False,
            "recipients_count": len(valid_targets),
            "sent_count": 0,
            "failed_count": 0,
            "boss_fallback_count": boss_fallback_count,
            "skipped_no_email": skipped_no_email,
            "message": (
                f"SMTP_HOST is not configured in backend/.env. "
                f"{len(valid_targets)} email notification(s){fb_txt} recorded in email_logs (not delivered yet)."
            ),
        }

    sent_count = 0
    failed_count = 0
    last_error = ""
    from_header = f"{config.SMTP_FROM_NAME} <{config.SMTP_FROM_EMAIL}>"

    try:
        server = _open_smtp_connection()
    except Exception as conn_err:
        err_msg = str(conn_err)
        for md, email_addr, emp_no, emp_name, boss_name in valid_targets:
            subj, _, _ = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info, boss_name=boss_name)
            _insert_email_log(conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj, "FAILED", err_msg)
        conn.commit()
        return {
            "configured": True,
            "recipients_count": len(valid_targets),
            "sent_count": 0,
            "failed_count": len(valid_targets),
            "boss_fallback_count": boss_fallback_count,
            "skipped_no_email": skipped_no_email,
            "error": err_msg,
            "message": f"SMTP connection failed ({err_msg}). {len(valid_targets)} notification(s) failed.",
        }

    try:
        for md, email_addr, emp_no, emp_name, boss_name in valid_targets:
            subj, plain_body, html_body = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info, boss_name=boss_name)
            msg = EmailMessage()
            msg["Subject"] = subj
            msg["From"] = from_header
            msg["To"] = email_addr
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                invite_pdf = build_invitation_pdf_bytes(emp_name, batch=batch, session_info=session_info)
                safe_no = "".join(ch for ch in (emp_no or emp_name) if ch.isalnum() or ch in ("-", "_")) or "Associate"
                msg.add_attachment(
                    invite_pdf,
                    maintype="application",
                    subtype="pdf",
                    filename=f"TPS_Invitation_{safe_no}.pdf",
                )
            except Exception as pdf_err:
                print(f"[TIEI INVITATION PDF WARNING] Could not attach PDF for {emp_no}: {pdf_err}")
            try:
                server.send_message(msg)
                sent_count += 1
                _insert_email_log(conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj, "SENT", "Boss fallback" if boss_name else "")
            except Exception as send_err:
                failed_count += 1
                last_error = str(send_err)
                _insert_email_log(conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj, "FAILED", last_error)
    finally:
        try:
            server.quit()
        except Exception:
            pass

    conn.commit()
    fb_txt = f" ({boss_fallback_count} via reporting boss)" if boss_fallback_count else ""
    summary = f"Sent {sent_count}/{len(valid_targets)} email notification(s){fb_txt}."
    if failed_count:
        summary += f" {failed_count} failed ({last_error})."
    if skipped_no_email:
        summary += f" {skipped_no_email} skipped (no email for trainee or boss)."
    return {
        "configured": True,
        "recipients_count": len(valid_targets),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "boss_fallback_count": boss_fallback_count,
        "skipped_no_email": skipped_no_email,
        "message": summary,
    }


def _build_presentation_board_email(emp_name, emp_no, mail_type, actor_name="", recipient_name="", batch_info="", eval_overall="", remarks=""):
    if mail_type == "manager_remarks_returned":
        subject = f"[TIEI TPS] Manager Remarks on Presentation Board: {emp_name} (#{emp_no})"
        greeting = f"Dear {recipient_name or emp_name},"
        intro = (
            f"Your reporting manager {actor_name or 'Manager'} reviewed your TPS Action Learning Presentation Board "
            f"and added remarks for revision before approving."
        )
        rows = [
            ("Associate", f"{emp_name} (#{emp_no})"),
            ("Batch / Program", batch_info or "TPS Program"),
            ("Reviewed By", actor_name or "Reporting Manager"),
            ("Manager Remarks", remarks or "Please review and update."),
            ("Action Required", "Open Presentation Board -> Read Remarks -> Update Steps 1–5 -> Resend to Manager"),
        ]
        cta_note = "Please update your presentation based on the remarks above and send it back to your Manager for approval."
        header_sub = "Manager Remarks & Revision Request"
    elif mail_type == "submitted_to_manager":
        subject = f"[TIEI TPS] Presentation Board Pending Manager Approval: {emp_name} (#{emp_no})"
        greeting = f"Dear {recipient_name or 'Manager'},"
        intro = (
            f"{emp_name} (#{emp_no}) has prepared Steps 1 to 5 of their TPS Action Learning Presentation Board "
            f"and submitted it for your review and approval."
        )
        rows = [
            ("Associate", f"{emp_name} (#{emp_no})"),
            ("Batch / Program", batch_info or "TPS Program"),
            ("Submitted By", actor_name or f"{emp_name} (#{emp_no})"),
            ("Action Required", "Open Presentation Board -> Review Steps 1–5 -> Enter Remarks & Click Approve"),
        ]
        cta_note = "Once you enter remarks and click Approve, the employee will be notified to update their deck and send it to the Trainer."
        header_sub = "Manager Approval Request"
    elif mail_type == "manager_approved":
        subject = f"[TIEI TPS] Presentation Board Approved by Manager: {emp_name} (#{emp_no})"
        greeting = f"Dear {recipient_name or emp_name},"
        intro = (
            f"Your reporting manager {actor_name or 'Manager'} has reviewed and approved Steps 1 to 5 "
            f"of your TPS Action Learning Presentation Board with remarks. Please review the remarks, "
            f"make any updates needed, and click 'Send to Trainer'."
        )
        rows = [
            ("Associate", f"{emp_name} (#{emp_no})"),
            ("Batch / Program", batch_info or "TPS Program"),
            ("Approved By", actor_name or "Reporting Manager"),
        ]
        if remarks:
            rows.append(("Manager Remarks", remarks))
        rows.append(("Next Step", "Open Presentation Board -> Review Remarks -> Update Steps 1–5 -> Click 'Send to Trainer'"))
        cta_note = "After the Trainer fills the final evaluation slide (Step 6) and approves, you will be able to generate your Slide Deck and download the .pptx."
        header_sub = "Manager Approval Completed"
    elif mail_type == "submitted_to_trainer":
        subject = f"[TIEI TPS] Presentation Board Ready for Review: {emp_name} (#{emp_no})"
        greeting = f"Dear {recipient_name or 'Trainer'},"
        intro = (
            f"{emp_name} (#{emp_no}) has completed Steps 1 to 5 (Manager Approved) of their TPS Action Learning Presentation Board "
            f"and submitted it for your final evaluation (last slide / Step 6)."
        )
        rows = [
            ("Associate", f"{emp_name} (#{emp_no})"),
            ("Batch / Program", batch_info or "TPS Program"),
            ("Submitted By", actor_name or f"{emp_name} (#{emp_no})"),
            ("Action Required", "Open Presentation Board -> Select Associate -> Fill Step 6 & Click Approve"),
        ]
        cta_note = "Please log in to the TIEI TPS Competency Portal, complete the final evaluation slide, and approve so the associate can generate their PPT."
        header_sub = "Presentation Board Review Request"
    else:
        subject = f"[TIEI TPS] Presentation Board Approved & Completed: {emp_name} (#{emp_no})"
        greeting = f"Dear {recipient_name or emp_name},"
        intro = (
            f"Trainer {actor_name or 'TPS Trainer'} has filled the final evaluation slide (Step 6) and approved "
            f"your TPS Action Learning Presentation Board. You can now generate your Slide Deck and download the PPT."
        )
        rows = [
            ("Associate", f"{emp_name} (#{emp_no})"),
            ("Batch / Program", batch_info or "TPS Program"),
            ("Evaluated & Approved By", actor_name or "TPS Trainer"),
            ("Overall Evaluation", eval_overall or "Completed"),
            ("Status", "Completed — PPT & Slide Deck Unlocked"),
        ]
        cta_note = "Log in to the TIEI TPS Competency Portal to generate your Slide Deck and download your completed .pptx presentation."
        header_sub = "Presentation Board Completed"

    plain_lines = [
        greeting, "", intro, "",
        *[f"- {k}: {v}" for k, v in rows],
        "", cta_note, "",
        "Regards,", "TIEI TPS Competency Portal",
    ]
    plain_body = "\n".join(plain_lines)

    table_rows_html = "".join(
        f'<tr><td style="padding:7px 12px;border:1px solid #E2E8F0;font-weight:600;color:#14243A;background:#F8FAFC;width:170px;">{escape(k)}</td>'
        f'<td style="padding:7px 12px;border:1px solid #E2E8F0;color:#334155;">{escape(v)}</td></tr>'
        for k, v in rows
    )
    html_body = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:600px;margin:0 auto;color:#14243A;">'
        '<div style="background:#123D65;color:#FFFFFF;padding:14px 20px;border-radius:8px 8px 0 0;">'
        '<div style="font-size:15px;font-weight:700;">TIEI TPS COMPETENCY PORTAL</div>'
        f'<div style="font-size:12px;color:#CBD5E1;">{escape(header_sub)}</div>'
        '</div>'
        '<div style="border:1px solid #E2E8F0;border-top:none;padding:20px;border-radius:0 0 8px 8px;background:#FFFFFF;">'
        f'<p style="margin:0 0 12px;">{escape(greeting)}</p>'
        f'<p style="margin:0 0 14px;color:#334155;">{escape(intro)}</p>'
        f'<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">{table_rows_html}</table>'
        f'<p style="margin:0 0 12px;font-size:13px;color:#475569;">{escape(cta_note)}</p>'
        '<p style="margin:0;font-size:12px;color:#64748B;">Regards,<br><strong>TIEI TPS Coordination Team</strong></p>'
        '</div></div>'
    )
    return subject, plain_body, html_body


def send_presentation_board_email(
    conn,
    target_emp,
    mail_type="submitted_to_trainer",
    recipient_email="",
    recipient_name="",
    actor_name="",
    batch_info="",
    eval_overall="",
    remarks="",
):
    """
    Sends presentation board workflow notifications:
      - 'submitted_to_manager': notifies reporting manager
      - 'manager_remarks_returned': notifies associate with manager remarks to revise
      - 'manager_approved': notifies associate that Send to Trainer is unlocked
      - 'submitted_to_trainer': notifies assigned trainer (or fallback coordinator)
      - 'trainer_completed': notifies associate (falling back to reporting boss if no email)
    Always logs to email_logs and gracefully handles unconfigured SMTP.
    """
    emp_no = str(target_emp.get("emp_no") or "").strip()
    emp_name = str(target_emp.get("name") or "Associate").strip()
    routed_via = "direct"

    to_email = str(recipient_email or "").strip()
    to_name = str(recipient_name or "").strip()
    if mail_type in ("trainer_completed", "manager_approved", "manager_remarks_returned") and (not to_email or "@" not in to_email):
        to_email, routed_via, boss_name = _resolve_recipient_email(conn, target_emp)
        if routed_via == "boss":
            to_name = f"{boss_name} (Reporting Boss of {emp_name})"
        else:
            to_name = emp_name

    subj, plain_body, html_body = _build_presentation_board_email(
        emp_name=emp_name,
        emp_no=emp_no,
        mail_type=mail_type,
        actor_name=actor_name,
        recipient_name=to_name,
        batch_info=batch_info,
        eval_overall=eval_overall,
        remarks=remarks,
    )

    if not to_email or "@" not in to_email:
        _insert_email_log(conn, "PB-WORKFLOW", emp_no, emp_name, "", mail_type, subj, "SKIPPED_NO_EMAIL", "No valid recipient email found")
        conn.commit()
        return {
            "configured": is_smtp_configured(),
            "sent": False,
            "recipient": "",
            "message": "No valid recipient email address found. Notification logged only.",
        }

    if not is_smtp_configured():
        _insert_email_log(conn, "PB-WORKFLOW", emp_no, emp_name, to_email, mail_type, subj, "SMTP_NOT_CONFIGURED", "SMTP_HOST not set in backend/.env")
        conn.commit()
        return {
            "configured": False,
            "sent": False,
            "recipient": to_email,
            "message": f"SMTP not configured in backend/.env. Notification to {to_email} recorded in email_logs.",
        }

    from_header = f"{config.SMTP_FROM_NAME} <{config.SMTP_FROM_EMAIL}>"
    try:
        server = _open_smtp_connection()
        try:
            msg = EmailMessage()
            msg["Subject"] = subj
            msg["From"] = from_header
            msg["To"] = to_email
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")
            server.send_message(msg)
        finally:
            try:
                server.quit()
            except Exception:
                pass
        note = "Boss fallback" if routed_via == "boss" else ""
        _insert_email_log(conn, "PB-WORKFLOW", emp_no, emp_name, to_email, mail_type, subj, "SENT", note)
        conn.commit()
        return {
            "configured": True,
            "sent": True,
            "recipient": to_email,
            "message": f"Email notification sent to {to_email}" + (" (via reporting boss)." if routed_via == "boss" else "."),
        }
    except Exception as exc:
        err_msg = str(exc)
        _insert_email_log(conn, "PB-WORKFLOW", emp_no, emp_name, to_email, mail_type, subj, "FAILED", err_msg)
        conn.commit()
        return {
            "configured": True,
            "sent": False,
            "recipient": to_email,
            "error": err_msg,
            "message": f"Email delivery to {to_email} failed ({err_msg}).",
        }

