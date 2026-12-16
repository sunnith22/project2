"""
TIEI TPS Competency Portal Email Notification Utility
Sends HTML + plain-text SMTP notifications for training batch schedules and added sessions,
and logs every notification attempt in the email_logs table (SQLite & PostgreSQL compatible).
"""

from datetime import datetime
from email.message import EmailMessage
from html import escape
import smtplib
import ssl

try:
    import config
except ImportError:
    from . import config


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


def _build_training_email(batch, member, mail_type="batch_scheduled", session_info=None):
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

    if mail_type == "session_added" and session_info:
        s_date = (session_info.get("session_date") or "-").strip()
        s_start = (session_info.get("start_time") or start_time).strip()
        s_end = (session_info.get("end_time") or end_time).strip()
        s_topic = (session_info.get("session_topic") or module_name).strip()

        subject = f"[TIEI TPS] New Training Session Added: {batch_name} ({s_date})"
        intro = f"A new training session has been added for your {category} batch {batch_name} ({batch_code})."
        rows = [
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
        intro = f"Your {category} training has been scheduled from {start_date} to {end_date}."
        rows = [
            ("Batch", f"{batch_name} ({batch_code})"),
            ("Category", category),
            ("Module / Topic", module_name),
            ("From Date", start_date),
            ("To Date", end_date),
            ("Timings", f"{start_time} - {end_time}"),
            ("Venue", venue),
            ("Trainer", trainer),
        ]

    text_lines = [
        f"Dear {emp_name} (#{emp_no}),",
        "",
        intro,
        "",
        *[f"- {k}: {v}" for k, v in rows],
        "",
        "Please make arrangements to attend all scheduled sessions on time.",
        "",
        "Regards,",
        "TIEI TPS Competency Portal",
    ]
    plain_body = "\n".join(text_lines)

    table_rows_html = "".join(
        f'<tr><td style="padding:7px 12px;border:1px solid #E2E8F0;font-weight:600;color:#14243A;background:#F8FAFC;width:165px;">{escape(k)}</td>'
        f'<td style="padding:7px 12px;border:1px solid #E2E8F0;color:#334155;">{escape(v)}</td></tr>'
        for k, v in rows
    )
    html_body = (
        '<div style="font-family:Segoe UI,Arial,sans-serif;max-width:600px;margin:0 auto;color:#14243A;">'
        '<div style="background:#123D65;color:#FFFFFF;padding:14px 20px;border-radius:8px 8px 0 0;">'
        '<div style="font-size:15px;font-weight:700;">TIEI TPS COMPETENCY PORTAL</div>'
        '<div style="font-size:12px;color:#CBD5E1;">Training Schedule Notification</div>'
        '</div>'
        '<div style="border:1px solid #E2E8F0;border-top:none;padding:20px;border-radius:0 0 8px 8px;background:#FFFFFF;">'
        f'<p style="margin:0 0 12px;">Dear <strong>{escape(emp_name)}</strong> (#{escape(emp_no)}),</p>'
        f'<p style="margin:0 0 14px;color:#334155;">{escape(intro)}</p>'
        f'<table style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:14px;">{table_rows_html}</table>'
        '<p style="margin:0 0 12px;font-size:13px;color:#475569;">Please make arrangements to attend all scheduled sessions on time.</p>'
        '<p style="margin:0;font-size:12px;color:#64748B;">Regards,<br><strong>TIEI TPS Coordination Team</strong></p>'
        '</div></div>'
    )
    return subject, plain_body, html_body


def send_batch_schedule_emails(conn, batch, members, mail_type="batch_scheduled", session_info=None):
    """
    Sends training schedule or added-session emails to all enrolled members with valid emails.
    Returns an honest delivery summary dict and logs attempts into email_logs.
    """
    batch_code = (batch.get("batch_code") or "").strip()
    valid_targets = []
    skipped_no_email = 0

    for m in members or []:
        md = dict(m) if not isinstance(m, dict) else m
        email_addr = str(md.get("email") or "").strip()
        emp_no = str(md.get("emp_no") or "").strip()
        emp_name = str(md.get("name") or md.get("emp_name") or "Associate").strip()
        if not email_addr or "@" not in email_addr:
            skipped_no_email += 1
            _insert_email_log(conn, batch_code, emp_no, emp_name, "", mail_type, "", "SKIPPED_NO_EMAIL", "No email address")
            continue
        valid_targets.append((md, email_addr, emp_no, emp_name))

    if not valid_targets:
        conn.commit()
        return {
            "configured": is_smtp_configured(),
            "recipients_count": 0,
            "sent_count": 0,
            "failed_count": 0,
            "skipped_no_email": skipped_no_email,
            "message": "No enrolled trainees have valid email addresses on file.",
        }

    if not is_smtp_configured():
        for md, email_addr, emp_no, emp_name in valid_targets:
            subj, _, _ = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info)
            _insert_email_log(
                conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj,
                "SMTP_NOT_CONFIGURED", "SMTP_HOST not set in backend/.env"
            )
        conn.commit()
        return {
            "configured": False,
            "recipients_count": len(valid_targets),
            "sent_count": 0,
            "failed_count": 0,
            "skipped_no_email": skipped_no_email,
            "message": (
                f"SMTP_HOST is not configured in backend/.env. "
                f"{len(valid_targets)} email notification(s) recorded in email_logs (not delivered yet)."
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
        for md, email_addr, emp_no, emp_name in valid_targets:
            subj, _, _ = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info)
            _insert_email_log(conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj, "FAILED", err_msg)
        conn.commit()
        return {
            "configured": True,
            "recipients_count": len(valid_targets),
            "sent_count": 0,
            "failed_count": len(valid_targets),
            "skipped_no_email": skipped_no_email,
            "error": err_msg,
            "message": f"SMTP connection failed ({err_msg}). {len(valid_targets)} notification(s) failed.",
        }

    try:
        for md, email_addr, emp_no, emp_name in valid_targets:
            subj, plain_body, html_body = _build_training_email(batch, md, mail_type=mail_type, session_info=session_info)
            msg = EmailMessage()
            msg["Subject"] = subj
            msg["From"] = from_header
            msg["To"] = email_addr
            msg.set_content(plain_body)
            msg.add_alternative(html_body, subtype="html")
            try:
                server.send_message(msg)
                sent_count += 1
                _insert_email_log(conn, batch_code, emp_no, emp_name, email_addr, mail_type, subj, "SENT")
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
    summary = f"Sent {sent_count}/{len(valid_targets)} email notification(s)."
    if failed_count:
        summary += f" {failed_count} failed ({last_error})."
    if skipped_no_email:
        summary += f" {skipped_no_email} skipped (missing email)."
    return {
        "configured": True,
        "recipients_count": len(valid_targets),
        "sent_count": sent_count,
        "failed_count": failed_count,
        "skipped_no_email": skipped_no_email,
        "message": summary,
    }
