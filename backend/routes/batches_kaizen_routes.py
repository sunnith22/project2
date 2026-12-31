import os
import io
import json
import time
import math
import random
from datetime import datetime, timedelta
from flask import Blueprint, current_app, render_template, jsonify, request, Response
import config
from init_db import upgrade_and_seed_hierarchy, ensure_app_schema
from emp_sync import (
    sync_employees_data,
    fetch_and_sync_from_api,
    resolve_unknown_employee_from_api,
    ensure_sync_columns
)
from kaizen_sync import (
    sync_kaizens_data,
    fetch_and_sync_kaizens_from_api,
    APPROVED_KAIZEN_STATUSES
)
from mailer import send_batch_schedule_emails, send_presentation_board_email
from digest_mailer import get_due_digest_windows, dispatch_progress_digest, _prev_month_bounds
from pptx_exporter import build_presentation_pptx_bytes
from core import (
    BASE_DIR, UPLOAD_FOLDER, UPLOAD_AVATAR_FOLDER, get_db,
    TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
    ADMIN_ROLES, ADMIN_EMP_NOS, is_tps_admin_user,
    is_emp_basic_certified, is_emp_advance_certified,
    PLANT_MAP_ZONES, map_working_area_to_zone,
    DEPT_GROUPS, map_working_area_to_dept_group,
    get_subordinate_emp_nos, KVP_MASTER, HIERARCHY_CONFIG,
    sync_completed_training_stages
)

batches_kaizen_bp = Blueprint('batches_kaizen_bp', __name__)


def _get_batch_row(cursor, batch_identifier):
    if str(batch_identifier).isdigit():
        row = cursor.execute('SELECT * FROM training_batches WHERE id = ? OR batch_code = ?', (int(batch_identifier), str(batch_identifier))).fetchone()
    else:
        row = cursor.execute('SELECT * FROM training_batches WHERE UPPER(batch_code) = ?', (str(batch_identifier).strip().upper(),)).fetchone()
    return dict(row) if row else None


def _expand_session_dates(start_date, end_date):
    try:
        sd = datetime.strptime(start_date[:10], '%Y-%m-%d')
        ed = datetime.strptime(end_date[:10], '%Y-%m-%d') if end_date else sd
        if ed < sd:
            ed = sd
        days = min((ed - sd).days + 1, 14)
        return [(sd + timedelta(days=i)).strftime('%Y-%m-%d') for i in range(days)]
    except Exception:
        return [start_date or datetime.now().strftime('%Y-%m-%d')]


def _sync_batch_counts(cursor, batch_id, batch_code):
    cnt_row = cursor.execute(
        'SELECT COUNT(*) FROM batch_enrollments WHERE batch_id = ? OR batch_code = ?',
        (batch_id, batch_code)
    ).fetchone()
    cnt = (cnt_row[0] if not isinstance(cnt_row, dict) else list(cnt_row.values())[0]) if cnt_row else 0
    cursor.execute('UPDATE training_batches SET enrolled_count = ? WHERE id = ?', (cnt, batch_id))
    return cnt


def _batch_filter_clause(cursor, identifier, prefix=''):
    """Builds a PostgreSQL-safe WHERE clause matching either integer batch_id or string batch_code."""
    s = str(identifier or '').strip()
    if s.isdigit():
        return f"({prefix}batch_id = ? OR {prefix}batch_code = ?)", [int(s), s]
    batch = _get_batch_row(cursor, s)
    if batch:
        return f"({prefix}batch_id = ? OR {prefix}batch_code = ?)", [batch['id'], batch['batch_code']]
    return f"UPPER({prefix}batch_code) = ?", [s.upper()]


PROBLEM_TYPE_UNITS = {
    "Risk Reduction": ["Level"],
    "ERGO Reduction": ["Level"],
    "Waste Reduction": ["KGS", "LITERS", "KWH"],
    "Cycle Time Reduction": ["Seconds"],
    "Minor Stop Reduction": ["Minutes"],
    "QAN Level Up": ["Level"],
    "Cost Reduction": ["Millions"],
    "HRD": [],
}
VALID_SEQPC_CATEGORIES = ("S", "E", "Q", "P", "C")


@batches_kaizen_bp.route('/api/komarigoto', methods=['GET', 'POST'])
def add_komarigoto():
    if request.method == 'GET':
        supervisor = request.args.get('supervisor') or request.args.get('emp_no')
        conn = get_db()
        ensure_app_schema(conn)
        cursor = conn.cursor()

        # Auto-sync any linked problems whose Kaizen Control Number is now Approved
        pending_linked = cursor.execute(
            "SELECT id, kaizen_control_no, status FROM komarigoto WHERE kaizen_control_no IS NOT NULL AND kaizen_control_no != '' AND status != 'Completed'"
        ).fetchall()
        if pending_linked:
            appvd_ctrls = {
                str(dict(r).get('control_no') or '').strip().upper()
                for r in cursor.execute("SELECT control_no, status FROM kaizen_requests").fetchall()
                if str(dict(r).get('status') or '').strip().upper() in APPROVED_KAIZEN_STATUSES
            }
            updated_any = False
            for pk in pending_linked:
                pd = dict(pk)
                if str(pd.get('kaizen_control_no') or '').strip().upper() in appvd_ctrls:
                    cursor.execute("UPDATE komarigoto SET status = 'Completed' WHERE id = ?", (pd['id'],))
                    updated_any = True
            if updated_any:
                conn.commit()

        sql = """
            SELECT k.*, e.name AS emp_name, e.emp_no AS emp_no, e.working_area AS working_area, e.hierarchy_role AS hierarchy_role
            FROM komarigoto k
            LEFT JOIN employees e ON k.emp_id = e.id
            WHERE 1=1
        """
        params = []
        if supervisor:
            sup_clean = str(supervisor).strip()
            user_row = cursor.execute(
                "SELECT emp_no, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?",
                (sup_clean.upper(),)
            ).fetchone()
            u_role = (user_row['hierarchy_role'] if isinstance(user_row, dict) else user_row[1]) if user_row else None
            if not is_tps_admin_user(u_role, sup_clean):
                u_emp = user_row['emp_no'] if isinstance(user_row, dict) else (user_row[0] if user_row else sup_clean)
                allowed = [u_emp] + get_subordinate_emp_nos(cursor, u_emp)
                placeholders = ','.join(['?'] * len(allowed))
                sql += f" AND e.emp_no IN ({placeholders})"
                params.extend(allowed)
        sql += " ORDER BY k.id DESC"
        rows = [dict(r) for r in cursor.execute(sql, params).fetchall()]
        conn.close()
        return jsonify(rows)

    data = request.get_json(silent=True) or {}
    emp_id = data.get('emp_id')
    challenge = data.get('challenge')
    problem_type = str(data.get('problem_type') or '').strip()
    if problem_type and problem_type not in PROBLEM_TYPE_UNITS:
        return jsonify({"error": f"Invalid Type of Problem: '{problem_type}'."}), 400
    unit = str(data.get('unit') or '').strip()
    if problem_type:
        allowed_units = PROBLEM_TYPE_UNITS[problem_type]
        if not allowed_units:
            unit = ''
        elif unit and unit not in allowed_units:
            return jsonify({"error": f"Invalid unit '{unit}' for {problem_type}. Allowed: {', '.join(allowed_units)}."}), 400
        elif not unit and len(allowed_units) == 1:
            unit = allowed_units[0]
    category = str(data.get('category') or 'P').strip().upper()
    if category not in VALID_SEQPC_CATEGORIES:
        category = 'P'
    current_cond = data.get('current_condition', '')
    target_cond = data.get('target_condition', '')
    impact = data.get('impact', '')
    priority = int(data.get('priority', 1))
    viewpoints = data.get('viewpoints_21', '')
    countermeasures = data.get('countermeasures', '')
    feasibility = data.get('feasibility', 'Feasible')
    unfeasible_reason = data.get('unfeasible_reason', '')
    status = (data.get('status') or 'Not Started').strip()
    if status not in ('Not Started', 'UnderProgress', 'Completed'):
        status = 'Not Started'
    kaizen_ctrl = str(data.get('kaizen_control_no') or '').strip().upper()

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    if status == 'Completed':
        if not kaizen_ctrl:
            conn.close()
            return jsonify({"error": "Kaizen Control Number is required to mark status as Completed."}), 400
        k_row = cursor.execute(
            "SELECT control_no, status FROM kaizen_requests WHERE UPPER(control_no) = ?",
            (kaizen_ctrl,)
        ).fetchone()
        if not k_row:
            conn.close()
            return jsonify({"error": f"Kaizen Control Number '{kaizen_ctrl}' not found in Kaizen records."}), 400
        k_st = str((dict(k_row).get('status') or '')).strip().upper()
        if k_st not in APPROVED_KAIZEN_STATUSES:
            status = 'UnderProgress'

    cursor.execute('''
        INSERT INTO komarigoto (
            emp_id, challenge, problem_type, unit, category, current_condition, target_condition,
            impact, priority, viewpoints_21, countermeasures, feasibility, unfeasible_reason, status, kaizen_control_no
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (emp_id, challenge, problem_type or None, unit or None, category, current_cond, target_cond, impact, priority, viewpoints, countermeasures, feasibility, unfeasible_reason, status, kaizen_ctrl or None))

    cursor.execute('UPDATE employees SET assignment_status = 2 WHERE id = ? AND assignment_status < 2', (emp_id,))
    conn.commit()
    new_id = cursor.lastrowid
    conn.close()
    return jsonify({"success": True, "id": new_id, "status": status})


@batches_kaizen_bp.route('/api/komarigoto/<int:kom_id>/status', methods=['POST'])
def update_komarigoto_status(kom_id):
    data = request.get_json(silent=True) or {}
    new_status = str(data.get('status') or '').strip()
    kaizen_ctrl = str(data.get('kaizen_control_no') or '').strip().upper()

    if new_status not in ('Not Started', 'UnderProgress', 'Completed'):
        return jsonify({"error": "Status must be 'Not Started', 'UnderProgress', or 'Completed'."}), 400

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    existing = cursor.execute("SELECT * FROM komarigoto WHERE id = ?", (kom_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"error": "Problem record not found"}), 404

    ex_dict = dict(existing)
    final_ctrl = kaizen_ctrl or str(ex_dict.get('kaizen_control_no') or '').strip().upper()
    message = f"Status updated to {new_status}."

    if new_status == 'Completed':
        if not final_ctrl:
            conn.close()
            return jsonify({"error": "Please enter the Kaizen Control Number to mark as Completed."}), 400
        k_row = cursor.execute(
            "SELECT control_no, status FROM kaizen_requests WHERE UPPER(control_no) = ?",
            (final_ctrl,)
        ).fetchone()
        if not k_row:
            conn.close()
            return jsonify({"error": f"Kaizen Control Number '{final_ctrl}' not found in Kaizen data."}), 400
        k_st = str(dict(k_row).get('status') or '').strip().upper()
        if k_st not in APPROVED_KAIZEN_STATUSES:
            new_status = 'UnderProgress'
            message = f"Kaizen {final_ctrl} is currently '{k_st}'. Linked to problem — status will automatically change to Completed once Approved in Kaizen data."

    cursor.execute(
        "UPDATE komarigoto SET status = ?, kaizen_control_no = ? WHERE id = ?",
        (new_status, final_ctrl or None, kom_id)
    )
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": kom_id, "status": new_status, "kaizen_control_no": final_ctrl, "message": message})


@batches_kaizen_bp.route('/api/komarigoto/<int:kom_id>', methods=['DELETE'])
def delete_komarigoto(kom_id):
    data = request.get_json(silent=True) or {}
    viewer_no = str(
        request.headers.get('X-User-Emp-No')
        or request.args.get('viewer_emp_no')
        or data.get('viewer_emp_no')
        or ''
    ).strip()
    viewer_role = str(
        request.headers.get('X-User-Role')
        or request.args.get('viewer_role')
        or data.get('viewer_role')
        or ''
    ).strip()

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    if viewer_no:
        vr = cursor.execute(
            "SELECT hierarchy_role FROM employees WHERE UPPER(emp_no) = ?",
            (viewer_no.upper(),)
        ).fetchone()
        if vr:
            viewer_role = (vr['hierarchy_role'] if isinstance(vr, dict) else vr[0]) or viewer_role

    if not is_tps_admin_user(viewer_role, viewer_no):
        conn.close()
        return jsonify({"success": False, "error": "Only a Trainer or TPS Coordinator can delete logged problems."}), 403

    existing = cursor.execute("SELECT id, emp_id FROM komarigoto WHERE id = ?", (kom_id,)).fetchone()
    if not existing:
        conn.close()
        return jsonify({"success": False, "error": "Problem record not found."}), 404

    cursor.execute("DELETE FROM komarigoto WHERE id = ?", (kom_id,))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "id": kom_id, "message": "Problem record deleted."})


@batches_kaizen_bp.route('/api/training_batches', methods=['GET', 'POST'])
def manage_training_batches():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    if request.method == 'POST':
        auth_role = request.headers.get('X-User-Role')
        auth_emp_no = request.headers.get('X-User-Emp-No')
        data = request.get_json(silent=True) or {}
        auth_role = auth_role or data.get('user_role')
        auth_emp_no = auth_emp_no or data.get('user_emp_no')

        # Verify Admin permission from DB too
        resolved_admin_name = data.get('created_by') or 'TPS Coordinator'
        if auth_emp_no:
            admin_row = cursor.execute('SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
            if admin_row:
                auth_role = admin_row['hierarchy_role'] if isinstance(admin_row, dict) else admin_row[1]
                resolved_admin_name = admin_row['name'] if isinstance(admin_row, dict) else admin_row[0]

        if not is_tps_admin_user(auth_role, auth_emp_no):
            conn.close()
            return jsonify({"success": False, "error": "Access Denied: Only TPS Coordinator (Admin) can schedule training batches."}), 403

        category = str(data.get('category', 'TPS Basics')).strip()
        if category not in ('TPS Basics', 'TPS Advance'):
            conn.close()
            return jsonify({"success": False, "error": "Category must be either 'TPS Basics' or 'TPS Advance'."}), 400

        eligible_roles = TPS_BASIC_ROLES if category == 'TPS Basics' else TPS_ADVANCE_ROLES

        batch_name = str(data.get('batch_name') or '').strip()
        module_name = str(data.get('module_name') or batch_name or f'{category} Training Session').strip()
        batch_name = batch_name or module_name
        venue = str(data.get('venue') or '').strip()
        trainer_name = str(data.get('trainer_name') or resolved_admin_name).strip()
        start_date = str(data.get('start_date') or '').strip()
        end_date = str(data.get('end_date') or start_date).strip()
        start_time = str(data.get('start_time') or '09:00').strip()
        end_time = str(data.get('end_time') or '17:00').strip()
        capacity = int(data.get('capacity') or 25)
        session_topic = str(data.get('session_topic') or module_name).strip()

        if not start_date or not venue:
            conn.close()
            return jsonify({"success": False, "error": "Date and Venue are required to schedule a training batch."}), 400

        raw_code = str(data.get('batch_code') or '').strip().upper()
        if not raw_code:
            prefix = 'TPS-BAS' if category == 'TPS Basics' else 'TPS-ADV'
            cnt_row = cursor.execute(
                'SELECT COUNT(*) FROM training_batches'
                ).fetchone()
            count_val = 0
            if cnt_row:
                count_val = (
                    cnt_row[0]
                    if not isinstance(cnt_row, dict)
                    else list(cnt_row.values())[0]) or 0
                seq = count_val + 1
                raw_code = f"{prefix}-{start_date.replace('-', '')}-{str(seq).zfill(2)}"

        # Prevent duplicate batch_code
        existing_b = cursor.execute('SELECT id FROM training_batches WHERE UPPER(batch_code) = ?', (raw_code,)).fetchone()
        if existing_b:
            raw_code = f"{raw_code}-{random.randint(10, 99)}"

        selected_emp_nos = data.get('emp_nos') or []
        selected_emp_ids = data.get('emp_ids') or []

        # Validate & load eligible trainees
        trainee_rows = []
        if selected_emp_nos:
            ph = ','.join(['?'] * len(selected_emp_nos))
            trainee_rows = cursor.execute(
                f'SELECT id, emp_no, name, email, reports_to_emp_no, working_area, hierarchy_role, training_status FROM employees WHERE UPPER(emp_no) IN ({ph})',
                [str(x).strip().upper() for x in selected_emp_nos]
            ).fetchall()
        elif selected_emp_ids:
            ph = ','.join(['?'] * len(selected_emp_ids))
            trainee_rows = cursor.execute(
                f'SELECT id, emp_no, name, email, reports_to_emp_no, working_area, hierarchy_role, training_status FROM employees WHERE id IN ({ph})',
                [int(x) for x in selected_emp_ids]
            ).fetchall()

        valid_trainees = []
        invalid_names = []
        for tr in trainee_rows:
            td = dict(tr)
            if td['hierarchy_role'] in eligible_roles:
                valid_trainees.append(td)
            else:
                invalid_names.append(f"{td['name']} ({td['hierarchy_role']})")

        if invalid_names:
            conn.close()
            return jsonify({
                "success": False,
                "error": f"Role eligibility mismatch for {category} ({'/'.join(eligible_roles)} only): {', '.join(invalid_names[:5])}"
            }), 400

        level_name = 'TPS Basics (AE & TL)' if category == 'TPS Basics' else 'TPS Advance (GL, AM & DM)'
        now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        cursor.execute('''
            INSERT INTO training_batches (
                batch_code, batch_name, category, level_name, module_name, trainer_name,
                venue, start_date, end_date, start_time, end_time,
                capacity, enrolled_count, status, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            raw_code, batch_name, category, level_name, module_name, trainer_name,
            venue, start_date, end_date, start_time, end_time,
            capacity, len(valid_trainees), 'Scheduled', resolved_admin_name, now_iso
        ))
        conn.commit()

        created_batch = cursor.execute(
            'SELECT * FROM training_batches WHERE batch_code = ?',(raw_code,)).fetchone()
        if not created_batch:
            conn.close()
            return jsonify({"success": False,"error": "Failed to create batch"}), 500
        batch_id = (
            created_batch['id']
            if isinstance(created_batch, dict)
            else created_batch[0])

        session_dates = _expand_session_dates(start_date, end_date)
        time_label = f"{start_time} - {end_time}"
        topic_with_time = f"{session_topic} ({time_label})"

        for tr in valid_trainees:
            if not tr:
                continue
            cursor.execute('''
                INSERT OR IGNORE INTO batch_enrollments (
                    batch_id, batch_code, emp_id, emp_no, emp_name, hierarchy_role,
                    working_area, category, completion_status, enrolled_by, enrolled_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Enrolled', ?, ?)
            ''', (batch_id, raw_code, tr['id'], tr['emp_no'], tr['name'], tr.get('hierarchy_role'), tr.get('working_area'), category, resolved_admin_name, now_iso))

            for s_date in session_dates:
                cursor.execute('''
                    INSERT INTO training_attendance (
                        batch_id, batch_code, emp_id, emp_no, emp_name, department,
                        session_date, session_topic, status, marked_by, marked_at, remarks
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                ''', (batch_id, raw_code, tr['id'], tr['emp_no'], tr['name'], tr['working_area'] or 'GD', s_date, topic_with_time, resolved_admin_name, now_iso, f'Venue: {venue}'))

            if (tr.get('training_status') or 0) < 1:
                cursor.execute('UPDATE employees SET training_status = 1 WHERE id = ?', (tr['id'],))

            cursor.execute(
                "UPDATE department_nominations SET status = 'Enrolled in Batch', batch_code = ? WHERE UPPER(emp_no) = ? AND status = 'Proposed'",
                (raw_code, str(tr['emp_no']).upper())
            )

        _sync_batch_counts(cursor, batch_id, raw_code)
        conn.commit()
        sync_completed_training_stages(conn)
        batch_dict = dict(created_batch)
        send_mails_flag = bool(data.get('send_mails', False))
        mail_result = None
        if send_mails_flag:
            mail_result = send_batch_schedule_emails(conn, batch_dict, valid_trainees, mail_type='batch_scheduled')
        conn.close()
        msg = f"Batch {raw_code} ({category}) scheduled with {len(valid_trainees)} trainees!"
        if mail_result and mail_result.get('message'):
            msg += f"\n{mail_result['message']}"
        return jsonify({
            "success": True,
            "batch": batch_dict,
            "enrolled_count": len(valid_trainees),
            "session_dates": session_dates,
            "mail_result": mail_result,
            "message": msg
        })

    # GET batches list
    sync_completed_training_stages(conn)
    viewer_emp_no = request.args.get('viewer_emp_no')
    rows = cursor.execute('SELECT * FROM training_batches ORDER BY start_date DESC, id DESC').fetchall()
    batches = []

    enrolled_codes = set()
    if viewer_emp_no:
        v_up = str(viewer_emp_no).strip().upper()
        erows = cursor.execute(
            "SELECT DISTINCT batch_code FROM batch_enrollments WHERE UPPER(emp_no) = ? UNION SELECT DISTINCT batch_code FROM training_attendance WHERE UPPER(emp_no) = ?",
            (v_up, v_up)
        ).fetchall()
        for er in erows:
            bc = er['batch_code'] if isinstance(er, dict) else er[0]
            if bc:
                enrolled_codes.add(str(bc).upper())

    for r in rows:
        b = dict(r)
        bc = b.get('batch_code') or ''
        bid = b.get('id')
        ecnt_row = cursor.execute('SELECT COUNT(*) FROM batch_enrollments WHERE batch_id = ? OR batch_code = ?', (bid, bc)).fetchone()
        ecnt = (ecnt_row[0] if not isinstance(ecnt_row, dict) else list(ecnt_row.values())[0]) if ecnt_row else 0
        if ecnt == 0:
            ecnt_row2 = cursor.execute('SELECT COUNT(DISTINCT emp_id) FROM training_attendance WHERE batch_id = ? OR batch_code = ?', (bid, bc)).fetchone()
            ecnt = (ecnt_row2[0] if not isinstance(ecnt_row2, dict) else list(ecnt_row2.values())[0]) if ecnt_row2 else 0

        cert_row = cursor.execute("SELECT COUNT(*) FROM batch_enrollments WHERE (batch_id = ? OR batch_code = ?) AND completion_status = 'Certified'", (bid, bc)).fetchone()
        cert_cnt = (cert_row[0] if not isinstance(cert_row, dict) else list(cert_row.values())[0]) if cert_row else 0

        sess_row = cursor.execute("SELECT COUNT(DISTINCT session_date) FROM training_attendance WHERE batch_id = ? OR batch_code = ?", (bid, bc)).fetchone()
        sess_cnt = (sess_row[0] if not isinstance(sess_row, dict) else list(sess_row.values())[0]) if sess_row else 0

        b['enrolled_count'] = ecnt
        b['certified_count'] = cert_cnt
        b['sessions_count'] = sess_cnt
        b['is_viewer_enrolled'] = bc.upper() in enrolled_codes
        batches.append(b)

    conn.close()
    return jsonify(batches)

@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>', methods=['DELETE'])
def delete_training_batch(batch_identifier):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    data = request.get_json(silent=True) or {}
    auth_role = request.headers.get('X-User-Role') or data.get('user_role') or request.args.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or data.get('user_emp_no') or request.args.get('user_emp_no')
    if auth_emp_no:
        ar = cursor.execute('SELECT hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[0]
    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied: Only TPS Trainer or TPS Coordinator can delete batches."}), 403

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    cursor.execute('DELETE FROM training_attendance WHERE batch_id = ? OR batch_code = ?', (batch['id'], batch['batch_code']))
    cursor.execute('DELETE FROM batch_enrollments WHERE batch_id = ? OR batch_code = ?', (batch['id'], batch['batch_code']))
    cursor.execute('DELETE FROM training_batches WHERE id = ?', (batch['id'],))
    conn.commit()
    conn.close()
    return jsonify({"success": True, "message": f"Batch {batch['batch_code']} deleted."})

@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>/members', methods=['GET', 'POST'])
def manage_batch_members(batch_identifier):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    batch = _get_batch_row(cursor, batch_identifier)

    if request.method == 'POST':
        auth_role = request.headers.get('X-User-Role')
        auth_emp_no = request.headers.get('X-User-Emp-No')
        data = request.get_json(silent=True) or {}
        auth_role = auth_role or data.get('user_role')
        auth_emp_no = auth_emp_no or data.get('user_emp_no')
        admin_name = data.get('enrolled_by') or 'TPS Coordinator'
        if auth_emp_no:
            ar = cursor.execute('SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
            if ar:
                auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[1]
                admin_name = ar['name'] if isinstance(ar, dict) else ar[0]

        if not is_tps_admin_user(auth_role, auth_emp_no):
            conn.close()
            return jsonify({"success": False, "error": "Access Denied: Only TPS Coordinator (Admin) can add batch trainees."}), 403

        if not batch:
            conn.close()
            return jsonify({"success": False, "error": "Batch not found"}), 404

        category = batch.get('category') or 'TPS Basics'
        eligible_roles = TPS_BASIC_ROLES if category == 'TPS Basics' else TPS_ADVANCE_ROLES
        emp_nos = data.get('emp_nos') or []
        emp_ids = data.get('emp_ids') or []

        trainee_rows = []
        if emp_nos:
            ph = ','.join(['?'] * len(emp_nos))
            trainee_rows = cursor.execute(
                f'SELECT id, emp_no, name, working_area, hierarchy_role, training_status FROM employees WHERE UPPER(emp_no) IN ({ph})',
                [str(x).strip().upper() for x in emp_nos]
            ).fetchall()
        elif emp_ids:
            ph = ','.join(['?'] * len(emp_ids))
            trainee_rows = cursor.execute(
                f'SELECT id, emp_no, name, working_area, hierarchy_role, training_status FROM employees WHERE id IN ({ph})',
                [int(x) for x in emp_ids]
            ).fetchall()

        valid_trainees = []
        invalid_names = []
        for tr in trainee_rows:
            td = dict(tr)
            if td['hierarchy_role'] in eligible_roles:
                valid_trainees.append(td)
            else:
                invalid_names.append(f"{td['name']} ({td['hierarchy_role']})")

        if invalid_names:
            conn.close()
            return jsonify({
                "success": False,
                "error": f"Ineligible roles for {category} ({'/'.join(eligible_roles)} only): {', '.join(invalid_names[:5])}"
            }), 400

        # Gather existing session dates for batch
        sess_rows = cursor.execute(
            'SELECT DISTINCT session_date, session_topic FROM training_attendance WHERE batch_id = ? OR batch_code = ? ORDER BY session_date ASC',
            (batch['id'], batch['batch_code'])
        ).fetchall()
        sessions = [(s['session_date'] if isinstance(s, dict) else s[0], s['session_topic'] if isinstance(s, dict) else s[1]) for s in sess_rows]
        if not sessions:
            s_dates = _expand_session_dates(batch.get('start_date'), batch.get('end_date'))
            topic = f"{batch.get('module_name') or batch.get('batch_name') or category} ({batch.get('start_time') or '09:00'} - {batch.get('end_time') or '17:00'})"
            sessions = [(sd, topic) for sd in s_dates]

        now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        added = 0
        for tr in valid_trainees:
            exists_e = cursor.execute(
                'SELECT id FROM batch_enrollments WHERE batch_code = ? AND emp_no = ?',
                (batch['batch_code'], tr['emp_no'])
            ).fetchone()
            if not exists_e:
                cursor.execute('''
                    INSERT INTO batch_enrollments (
                        batch_id, batch_code, emp_id, emp_no, emp_name, hierarchy_role,
                        working_area, category, completion_status, enrolled_by, enrolled_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Enrolled', ?, ?)
                ''', (batch['id'], batch['batch_code'], tr['id'], tr['emp_no'], tr['name'], tr['hierarchy_role'], tr['working_area'], category, admin_name, now_iso))
                added += 1

            for s_date, s_topic in sessions:
                exists_a = cursor.execute(
                    'SELECT id FROM training_attendance WHERE batch_code = ? AND emp_no = ? AND session_date = ?',
                    (batch['batch_code'], tr['emp_no'], s_date)
                ).fetchone()
                if not exists_a:
                    cursor.execute('''
                        INSERT INTO training_attendance (
                            batch_id, batch_code, emp_id, emp_no, emp_name, department,
                            session_date, session_topic, status, marked_by, marked_at, remarks
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
                    ''', (batch['id'], batch['batch_code'], tr['id'], tr['emp_no'], tr['name'], tr['working_area'] or 'GD', s_date, s_topic, admin_name, now_iso, f"Venue: {batch.get('venue') or ''}"))

            if (tr.get('training_status') or 0) < 1:
                cursor.execute('UPDATE employees SET training_status = 1 WHERE id = ?', (tr['id'],))
            cursor.execute(
                "UPDATE department_nominations SET status = 'Enrolled in Batch', batch_code = ? WHERE UPPER(emp_no) = ? AND status = 'Proposed'",
                (batch['batch_code'], str(tr['emp_no']).upper())
            )

        total_now = _sync_batch_counts(cursor, batch['id'], batch['batch_code'])
        conn.commit()
        conn.close()
        return jsonify({"success": True, "added_count": added, "enrolled_count": total_now})

    # GET members of batch
    if not batch:
        conn.close()
        return jsonify([])
    b_id = batch['id']
    b_code = batch['batch_code']

    rows = cursor.execute('''
        SELECT e.id, e.emp_no, e.name, e.designation, e.working_area, e.hierarchy_role,
               e.hierarchy_rank, e.avatar, e.boss_name,
               e.practitioner_certified, e.champion_certified,
               COALESCE(e.tps_basic_certified, 0) as tps_basic_certified,
               COALESCE(e.tps_advance_certified, 0) as tps_advance_certified,
               MAX(COALESCE(be.completion_status, 'Enrolled')) as completion_status,
               COUNT(ta.id) as total_sessions,
               SUM(CASE WHEN ta.status = 'Present' THEN 1 ELSE 0 END) as attended_sessions
        FROM batch_enrollments be
        JOIN employees e ON be.emp_id = e.id
        LEFT JOIN training_attendance ta ON (ta.emp_id = e.id AND (ta.batch_id = ? OR ta.batch_code = ?))
        WHERE be.batch_id = ? OR be.batch_code = ?
        GROUP BY e.id, e.emp_no, e.name, e.designation, e.working_area, e.hierarchy_role,
                 e.hierarchy_rank, e.avatar, e.boss_name, e.practitioner_certified,
                 e.champion_certified, e.tps_basic_certified, e.tps_advance_certified
        ORDER BY e.hierarchy_rank ASC, e.name ASC
    ''', (b_id, b_code, b_id, b_code)).fetchall()

    members = []
    for r in rows:
        d = dict(r)
        d['batch_code'] = b_code
        d['attendance_pct'] = round((d['attended_sessions'] / d['total_sessions'] * 100), 1) if d['total_sessions'] > 0 else 0.0
        d['is_eligible'] = d['attendance_pct'] >= 80.0
        d['is_basic_certified'] = is_emp_basic_certified(d)
        d['is_advance_certified'] = is_emp_advance_certified(d)
        members.append(d)

    # Fallback if attendance rows existed without batch_enrollments
    if not members:
        att_rows = cursor.execute('''
            SELECT e.id, e.emp_no, e.name, e.designation, e.working_area, e.hierarchy_role,
                   e.hierarchy_rank, e.avatar, e.boss_name, e.practitioner_certified, e.champion_certified,
                   COALESCE(e.tps_basic_certified, 0) as tps_basic_certified,
                   COALESCE(e.tps_advance_certified, 0) as tps_advance_certified,
                   COUNT(ta.id) as total_sessions,
                   SUM(CASE WHEN ta.status = 'Present' THEN 1 ELSE 0 END) as attended_sessions
            FROM training_attendance ta
            JOIN employees e ON ta.emp_id = e.id
            WHERE ta.batch_id = ? OR ta.batch_code = ?
            GROUP BY e.id, e.emp_no, e.name, e.designation, e.working_area, e.hierarchy_role,
                     e.hierarchy_rank, e.avatar, e.boss_name, e.practitioner_certified,
                     e.champion_certified, e.tps_basic_certified, e.tps_advance_certified
            ORDER BY e.hierarchy_rank ASC, e.name ASC
        ''', (b_id, b_code)).fetchall()
        for r in att_rows:
            d = dict(r)
            d['batch_code'] = b_code
            d['completion_status'] = 'Enrolled'
            d['attendance_pct'] = round((d['attended_sessions'] / d['total_sessions'] * 100), 1) if d['total_sessions'] > 0 else 0.0
            d['is_eligible'] = d['attendance_pct'] >= 80.0
            d['is_basic_certified'] = is_emp_basic_certified(d)
            d['is_advance_certified'] = is_emp_advance_certified(d)
            members.append(d)

    conn.close()
    return jsonify(members)

@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>/members/<emp_no>', methods=['DELETE'])
def remove_batch_member(batch_identifier, emp_no):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    auth_role = request.headers.get('X-User-Role')
    auth_emp_no = request.headers.get('X-User-Emp-No')
    if auth_emp_no:
        ar = cursor.execute('SELECT hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[0]
    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied"}), 403

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    cursor.execute('DELETE FROM batch_enrollments WHERE (batch_id = ? OR batch_code = ?) AND UPPER(emp_no) = ?', (batch['id'], batch['batch_code'], emp_no.upper()))
    cursor.execute('DELETE FROM training_attendance WHERE (batch_id = ? OR batch_code = ?) AND UPPER(emp_no) = ?', (batch['id'], batch['batch_code'], emp_no.upper()))
    total_now = _sync_batch_counts(cursor, batch['id'], batch['batch_code'])
    conn.commit()
    conn.close()
    return jsonify({"success": True, "enrolled_count": total_now})

@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>/sessions', methods=['GET', 'POST', 'DELETE'])
def add_batch_session(batch_identifier):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    if request.method == 'GET':
        rows = cursor.execute(
            '''SELECT session_date,
                      MAX(COALESCE(session_topic, '')) AS session_topic,
                      COUNT(*) AS total_records,
                      SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END) AS present_count,
                      SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END) AS absent_count
               FROM training_attendance
               WHERE batch_id = ? OR batch_code = ?
               GROUP BY session_date
               ORDER BY session_date ASC''',
            (batch['id'], batch['batch_code'])
        ).fetchall()
        conn.close()
        return jsonify([dict(r) for r in rows])

    data = request.get_json(silent=True) or {}
    auth_role = request.headers.get('X-User-Role') or data.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or data.get('user_emp_no')
    admin_name = 'TPS Coordinator'
    if auth_emp_no:
        ar = cursor.execute('SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[1]
            admin_name = ar['name'] if isinstance(ar, dict) else ar[0]
    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied"}), 403

    if request.method == 'DELETE':
        session_date = str(request.args.get('session_date') or data.get('session_date') or '').strip()
        if not session_date:
            conn.close()
            return jsonify({"success": False, "error": "Session date is required to delete a session."}), 400
        cursor.execute(
            'DELETE FROM training_attendance WHERE (batch_id = ? OR batch_code = ?) AND session_date = ?',
            (batch['id'], batch['batch_code'], session_date)
        )
        deleted_rows = cursor.rowcount
        conn.commit()
        conn.close()
        return jsonify({"success": True, "session_date": session_date, "deleted_rows": deleted_rows})

    session_date = str(data.get('session_date') or '').strip()
    start_time = str(data.get('start_time') or batch.get('start_time') or '09:00').strip()
    end_time = str(data.get('end_time') or batch.get('end_time') or '17:00').strip()
    session_topic = str(data.get('session_topic') or batch.get('module_name') or 'Training Session').strip()
    if not session_date:
        conn.close()
        return jsonify({"success": False, "error": "Session date is required"}), 400

    topic_label = f"{session_topic} ({start_time} - {end_time})"
    members = cursor.execute(
        '''SELECT be.emp_id, be.emp_no, be.emp_name, be.working_area, e.email, e.reports_to_emp_no
           FROM batch_enrollments be
           LEFT JOIN employees e ON (be.emp_id = e.id OR UPPER(be.emp_no) = UPPER(e.emp_no))
           WHERE be.batch_id = ? OR be.batch_code = ?''',
        (batch['id'], batch['batch_code'])
    ).fetchall()
    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    created = 0
    for m in members:
        md = dict(m)
        exists = cursor.execute(
            'SELECT id FROM training_attendance WHERE batch_code = ? AND emp_no = ? AND session_date = ?',
            (batch['batch_code'], md['emp_no'], session_date)
        ).fetchone()
        if not exists:
            cursor.execute('''
                INSERT INTO training_attendance (
                    batch_id, batch_code, emp_id, emp_no, emp_name, department,
                    session_date, session_topic, status, marked_by, marked_at, remarks
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'Pending', ?, ?, ?)
            ''', (batch['id'], batch['batch_code'], md['emp_id'], md['emp_no'], md['emp_name'], md['working_area'] or 'GD', session_date, topic_label, admin_name, now_iso, f"Venue: {batch.get('venue') or ''}"))
            created += 1

    conn.commit()
    send_mails_flag = bool(data.get('send_mails', True))
    mail_result = None
    if send_mails_flag and members:
        mail_result = send_batch_schedule_emails(
            conn,
            batch,
            members,
            mail_type='session_added',
            session_info={
                'session_date': session_date,
                'start_time': start_time,
                'end_time': end_time,
                'session_topic': session_topic
            }
        )
    conn.close()
    return jsonify({
        "success": True,
        "created_attendance_rows": created,
        "session_date": session_date,
        "session_topic": topic_label,
        "mail_result": mail_result
    })


@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>/send_mails', methods=['POST'])
def send_batch_schedule_notifications(batch_identifier):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    data = request.get_json(silent=True) or {}
    auth_role = request.headers.get('X-User-Role') or data.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or data.get('user_emp_no')
    if auth_emp_no:
        ar = cursor.execute('SELECT hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[0]
    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied"}), 403

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    members = cursor.execute(
        '''SELECT be.emp_id, be.emp_no, be.emp_name, be.working_area, e.email, e.reports_to_emp_no
           FROM batch_enrollments be
           LEFT JOIN employees e ON (be.emp_id = e.id OR UPPER(be.emp_no) = UPPER(e.emp_no))
           WHERE be.batch_id = ? OR be.batch_code = ?''',
        (batch['id'], batch['batch_code'])
    ).fetchall()
    mail_result = send_batch_schedule_emails(conn, batch, members, mail_type='batch_scheduled')
    conn.close()
    return jsonify({
        "success": True,
        "mail_result": mail_result,
        "message": mail_result.get('message')
    })

@batches_kaizen_bp.route('/api/training_batches/<batch_identifier>/certify', methods=['POST'])
def certify_batch_members(batch_identifier):
    """Certifies enrolled trainees in a TPS Basics (Green) or TPS Advance (Orange) batch."""
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    data = request.get_json(silent=True) or {}
    auth_role = request.headers.get('X-User-Role') or data.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or data.get('user_emp_no')
    signatory = data.get('signatory') or 'TPS Coordinator (TIEI)'
    if auth_emp_no:
        ar = cursor.execute('SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[1]
            if not data.get('signatory'):
                signatory = f"{ar['name'] if isinstance(ar, dict) else ar[0]} (TPS Coordinator)"

    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied: Only TPS Coordinator can certify trainees."}), 403

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    category = batch.get('category') or 'TPS Basics'
    level_label = 'TPS Basics (AE & TL)' if category == 'TPS Basics' else 'TPS Advance (GL / AM / DM)'
    emp_nos = [str(x).strip().upper() for x in (data.get('emp_nos') or []) if str(x).strip()]

    if emp_nos:
        ph = ','.join(['?'] * len(emp_nos))
        enroll_rows = cursor.execute(
            f'SELECT emp_id, emp_no, emp_name FROM batch_enrollments WHERE (batch_id = ? OR batch_code = ?) AND UPPER(emp_no) IN ({ph})',
            [batch['id'], batch['batch_code']] + emp_nos
        ).fetchall()
    else:
        enroll_rows = cursor.execute(
            'SELECT emp_id, emp_no, emp_name FROM batch_enrollments WHERE batch_id = ? OR batch_code = ?',
            (batch['id'], batch['batch_code'])
        ).fetchall()

    certified_list = []
    today_str = datetime.now().strftime('%Y-%m-%d')

    for er in enroll_rows:
        ed = dict(er)
        eid = ed['emp_id']
        eno = ed['emp_no']
        ename = ed['emp_name']

        if category == 'TPS Advance':
            cursor.execute(
                'UPDATE employees SET tps_advance_certified = 1, champion_certified = 1, current_level = 3, target_level = 4, training_status = 2, tps_stage = 15 WHERE id = ?',
                (eid,)
            )
        else:
            cursor.execute(
                'UPDATE employees SET tps_basic_certified = 1, practitioner_certified = 1, current_level = 2, target_level = 3, training_status = 2, tps_stage = 8 WHERE id = ?',
                (eid,)
            )

        cursor.execute(
            "UPDATE batch_enrollments SET completion_status = 'Certified' WHERE (batch_id = ? OR batch_code = ?) AND emp_id = ?",
            (batch['id'], batch['batch_code'], eid)
        )
        cursor.execute(
            "UPDATE department_nominations SET status = 'Training Completed', batch_code = ? WHERE UPPER(emp_no) = ?",
            (batch['batch_code'], str(eno).upper())
        )

        # Insert certificate record if not already issued for this batch & category
        existing_cert = cursor.execute(
            'SELECT id FROM certifications WHERE emp_id = ? AND batch_code = ? AND level_name = ?',
            (eid, batch['batch_code'], level_label)
        ).fetchone()
        if not existing_cert:
            cert_no = f"TIEI/{'ADV' if category == 'TPS Advance' else 'BSC'}/2026/{eno}-{random.randint(10,99)}"
            cursor.execute('''
                INSERT INTO certifications (cert_no, emp_id, emp_name, level_name, issue_date, signatory, status, batch_code)
                VALUES (?, ?, ?, ?, ?, ?, 'Active', ?)
            ''', (cert_no, eid, ename, level_label, today_str, signatory, batch['batch_code']))
        certified_list.append(eno)

    # Check if all enrolled trainees are certified -> update batch status
    rem_row = cursor.execute(
        "SELECT COUNT(*) FROM batch_enrollments WHERE (batch_id = ? OR batch_code = ?) AND completion_status != 'Certified'",
        (batch['id'], batch['batch_code'])
    ).fetchone()
    rem = (rem_row[0] if not isinstance(rem_row, dict) else list(rem_row.values())[0]) if rem_row else 0
    if certified_list and rem == 0:
        cursor.execute("UPDATE training_batches SET status = 'Completed' WHERE id = ?", (batch['id'],))

    conn.commit()
    conn.close()
    return jsonify({
        "success": True,
        "certified_count": len(certified_list),
        "category": category,
        "certified_emp_nos": certified_list
    })

@batches_kaizen_bp.route('/api/kaizen_requests')
def get_kaizens():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    supervisor = request.args.get('supervisor') or request.args.get('emp_no')
    status = request.args.get('status')
    month = request.args.get('month')
    search = request.args.get('search')

    query = 'SELECT * FROM kaizen_requests WHERE 1=1'
    params = []

    if supervisor:
        sup_clean = str(supervisor).strip().upper()
        sup_emp = cursor.execute(
            'SELECT emp_no, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?',
            (sup_clean,)
        ).fetchone()
        s_role = (sup_emp['hierarchy_role'] if isinstance(sup_emp, dict) else sup_emp[1]) if sup_emp else None
        if not is_tps_admin_user(s_role, sup_clean):
            u_emp = sup_emp['emp_no'] if isinstance(sup_emp, dict) else (sup_emp[0] if sup_emp else sup_clean)
            allowed = [u_emp] + get_subordinate_emp_nos(cursor, u_emp)
            variants = set()
            for x in allowed:
                xu = str(x).strip().upper()
                variants.add(xu)
                if xu.isdigit():
                    variants.add(xu.lstrip('0') or '0')
                    variants.add(xu.zfill(5))
            v_list = sorted(variants)
            placeholders = ','.join(['?'] * len(v_list))
            query += f' AND UPPER(emp_no) IN ({placeholders})'
            params.extend(v_list)

    if status and status != 'ALL':
        query += ' AND UPPER(status) = ?'
        params.append(status.strip().upper())
    if month and month != 'ALL':
        query += ' AND UPPER(COALESCE(month_year, \'\')) = ?'
        params.append(month.strip().upper())
    if search:
        sq = f'%{search.strip().upper()}%'
        query += ' AND (UPPER(COALESCE(control_no, \'\')) LIKE ? OR UPPER(COALESCE(emp_name, \'\')) LIKE ? OR UPPER(COALESCE(emp_no, \'\')) LIKE ? OR UPPER(COALESCE(work_name, \'\')) LIKE ? OR UPPER(COALESCE(department_name, line, \'\')) LIKE ? OR UPPER(COALESCE(actions, \'\')) LIKE ?)'
        params.extend([sq, sq, sq, sq, sq, sq])

    query += ' ORDER BY id DESC'
    rows = cursor.execute(query, params).fetchall()
    kaizens = [dict(r) for r in rows]
    conn.close()
    return jsonify(kaizens)


@batches_kaizen_bp.route('/api/proposals/kaizen_analytics')
def get_proposals_kaizen_analytics():
    """
    Department-scoped Kaizen/Suggestion analytics for the Proposals tab:
    - TPS Coordinator & TPS Trainer: all departments (with optional ?dept= filter)
    - Regular employees / supervisors: scoped to their own department
    """
    from datetime import datetime as _dt
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    emp_no_arg = (request.args.get('emp_no') or request.args.get('supervisor') or '').strip()
    dept_raw = (request.args.get('depts') or request.args.get('dept') or 'ALL').strip()
    month_raw = (request.args.get('months') or request.args.get('month') or 'ALL').strip()
    tl_dept_filter = (request.args.get('tl_dept') or 'ALL').strip()

    selected_depts = [x.strip() for x in dept_raw.split(',') if x.strip() and x.strip().upper() != 'ALL']
    selected_depts_up = {x.upper() for x in selected_depts}
    selected_months = [x.strip() for x in month_raw.split(',') if x.strip() and x.strip().upper() != 'ALL']
    selected_months_up = {x.upper() for x in selected_months}

    is_admin = False
    viewer_dept = ''
    viewer_dept_code = ''
    allowed_emp_vars = set()
    if emp_no_arg:
        user_row = cursor.execute(
            'SELECT emp_no, hierarchy_role, working_area, dept_code FROM employees WHERE UPPER(emp_no) = ?',
            (emp_no_arg.upper(),)
        ).fetchone()
        if user_row:
            u = dict(user_row)
            is_admin = is_tps_admin_user(u.get('hierarchy_role'), u.get('emp_no'))
            viewer_dept = (u.get('working_area') or '').strip()
            viewer_dept_code = (u.get('dept_code') or '').strip()
            if not is_admin:
                scoped_nos = [u.get('emp_no') or emp_no_arg] + get_subordinate_emp_nos(cursor, u.get('emp_no') or emp_no_arg)
                for sn in scoped_nos:
                    s_up = str(sn or '').strip().upper()
                    if not s_up:
                        continue
                    allowed_emp_vars.add(s_up)
                    if s_up.isdigit():
                        allowed_emp_vars.add(s_up.lstrip('0') or '0')
                        allowed_emp_vars.add(s_up.zfill(5))
        else:
            is_admin = is_tps_admin_user(None, emp_no_arg)
            if not is_admin:
                allowed_emp_vars.add(emp_no_arg.upper())

    all_rows = [dict(r) for r in cursor.execute('SELECT * FROM kaizen_requests').fetchall()]
    emp_rows = [dict(r) for r in cursor.execute('SELECT id, emp_no, name, hierarchy_role, reports_to_emp_no, boss_name, working_area FROM employees').fetchall()]
    conn.close()

    emp_by_no = {}
    for er in emp_rows:
        eno = str(er.get('emp_no') or '').strip().upper()
        if not eno:
            continue
        emp_by_no[eno] = er
        if eno.isdigit():
            emp_by_no.setdefault(eno.lstrip('0') or '0', er)
            emp_by_no.setdefault(eno.zfill(5), er)

    all_depts = sorted({
        (r.get('department_name') or r.get('line') or '').strip()
        for r in all_rows
        if (r.get('department_name') or r.get('line') or '').strip()
    })

    if is_admin:
        if selected_depts_up:
            dept_scoped = [
                r for r in all_rows
                if (r.get('department_name') or r.get('line') or '').strip().upper() in selected_depts_up
            ]
        else:
            dept_scoped = all_rows
    else:
        vd_up = viewer_dept.upper()
        vc_up = viewer_dept_code.upper()
        # Match by department name/code when populated, OR by viewer + subordinate emp_nos (handles generic 'PRODUCTION' dept)
        ignore_generic = vd_up in ('', 'PRODUCTION', 'GD', 'TNGA', 'PLANT', 'ALL')
        dept_scoped = [
            r for r in all_rows
            if (not ignore_generic and vd_up and (r.get('department_name') or r.get('line') or '').strip().upper() == vd_up)
            or (vc_up and (r.get('department_no') or '').strip().upper() == vc_up)
            or (allowed_emp_vars and str(r.get('emp_no') or '').strip().upper() in allowed_emp_vars)
        ]

    def _month_sort_key(label):
        s = (label or '').strip()
        for fmt in ('%b %Y', '%B %Y', '%b-%Y', '%Y-%m', '%m/%Y', '%b-%y', '%b %y'):
            try:
                return _dt.strptime(s, fmt)
            except ValueError:
                pass
        return _dt(9999, 12, 31)

    all_months = sorted({
        (r.get('month_year') or '').strip()
        for r in dept_scoped
        if (r.get('month_year') or '').strip()
    }, key=_month_sort_key)

    if selected_months_up:
        scoped = [
            r for r in dept_scoped
            if (r.get('month_year') or '').strip().upper() in selected_months_up
        ]
    else:
        scoped = dept_scoped

    # 1. Monthly Trend + Per-Month Click Details

    approved_set = set(APPROVED_KAIZEN_STATUSES)
    month_counts = {}
    month_approved_counts = {}
    month_approved_points = {}
    month_details = {}
    for r in scoped:
        m = (r.get('month_year') or '').strip()
        if not m:
            continue
        month_counts[m] = month_counts.get(m, 0) + 1
        md = month_details.setdefault(m, {"total": 0, "approved": 0, "total_points": 0, "items": []})
        md["total"] += 1
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        pts_val = int(r.get('points') or 0)
        if st_up in approved_set:
            md["approved"] += 1
            month_approved_counts[m] = month_approved_counts.get(m, 0) + 1
            month_approved_points[m] = month_approved_points.get(m, 0) + pts_val
        md["total_points"] += pts_val
        md["items"].append({
            "control_no": r.get('control_no') or '-',
            "emp_no": r.get('emp_no') or '',
            "emp_name": r.get('emp_name') or 'Associate',
            "department": (r.get('department_name') or r.get('line') or 'GD').strip(),
            "work_name": r.get('work_name') or '-',
            "points": pts_val,
            "total_cost": float(r.get('total_cost') or 0),
            "status": st_up
        })

    for m, md in month_details.items():
        md["items"].sort(key=lambda x: x["points"], reverse=True)
        md["items"] = md["items"][:50]

    sorted_months = sorted(month_counts.keys(), key=_month_sort_key)

    # 2. High Value - Top Points
    pts_rows = sorted(
        [r for r in scoped if int(r.get('points') or 0) > 0],
        key=lambda x: int(x.get('points') or 0),
        reverse=True
    )[:8]
    top_points_labels = [
        f"{(r.get('emp_name') or r.get('emp_no') or 'Associate')[:16]} ({r.get('control_no') or ''})"
        for r in pts_rows
    ]
    top_points_vals = [int(r.get('points') or 0) for r in pts_rows]

    # 3. Department-Wise Kaizens, Approved Department Scores & TL-Wise Kaizens
    dept_agg = {}
    tl_agg = {}
    tl_rows_source = scoped
    if tl_dept_filter and tl_dept_filter.upper() != 'ALL':
        tl_rows_source = [
            r for r in scoped
            if (r.get('department_name') or r.get('line') or 'GD').strip().upper() == tl_dept_filter.upper()
        ]

    for r in scoped:
        dname = (r.get('department_name') or r.get('line') or 'GD').strip() or 'GD'
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        is_app = st_up in approved_set
        pts_val = int(r.get('points') or 0)

        da = dept_agg.setdefault(dname, {"proposed": 0, "approved": 0, "approved_points": 0})
        da["proposed"] += 1
        if is_app:
            da["approved"] += 1
            da["approved_points"] += pts_val

    for r in tl_rows_source:
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        is_app = st_up in approved_set
        pts_val = int(r.get('points') or 0)

        eno = str(r.get('emp_no') or '').strip().upper()
        emp_obj = emp_by_no.get(eno) or (emp_by_no.get(eno.zfill(5)) if eno.isdigit() else None)
        tl_name = None
        if emp_obj:
            if emp_obj.get('hierarchy_role') == 'TL':
                tl_name = emp_obj.get('name')
            else:
                # Only attribute to an actual Team Leader (TL) in the reporting chain;
                # never fall back to GL/AM/DM/Manager approvers or boss_name.
                visited_nos = set()
                cur_obj = emp_obj
                while cur_obj:
                    boss_no = str(cur_obj.get('reports_to_emp_no') or '').strip().upper()
                    if not boss_no or boss_no in visited_nos:
                        break
                    visited_nos.add(boss_no)
                    boss_obj = (
                        emp_by_no.get(boss_no)
                        or (emp_by_no.get(boss_no.lstrip('0') or '0') if boss_no.isdigit() else None)
                        or (emp_by_no.get(boss_no.zfill(5)) if boss_no.isdigit() else None)
                    )
                    if not boss_obj:
                        break
                    if boss_obj.get('hierarchy_role') == 'TL':
                        tl_name = boss_obj.get('name')
                        break
                    cur_obj = boss_obj
        if tl_name:
            ta = tl_agg.setdefault(tl_name, {"proposed": 0, "approved": 0, "points": 0, "approved_points": 0})
            ta["proposed"] += 1
            ta["points"] += pts_val
            if is_app:
                ta["approved"] += 1
                ta["approved_points"] += pts_val

    sorted_depts = sorted(dept_agg.items(), key=lambda kv: kv[1]["proposed"], reverse=True)[:12]
    sorted_dept_scores = sorted(dept_agg.items(), key=lambda kv: kv[1]["approved_points"], reverse=True)[:12]

    # Monthly-wise Department Scores (Approved Points per department across selected months)
    dept_month_pts = {}
    for r in scoped:
        m_lbl = (r.get('month_year') or '').strip()
        if not m_lbl:
            continue
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        if st_up not in approved_set:
            continue
        dname = (r.get('department_name') or r.get('line') or 'GD').strip() or 'GD'
        pts_val = int(r.get('points') or 0)
        d_map = dept_month_pts.setdefault(dname, {})
        d_map[m_lbl] = d_map.get(m_lbl, 0) + pts_val

    top_score_depts = [k for k, _ in sorted_dept_scores[:8]]
    dept_scores_monthly_datasets = [
        {"label": dname, "data": [dept_month_pts.get(dname, {}).get(m, 0) for m in sorted_months]}
        for dname in top_score_depts
    ]

    # Sort TL-wise from more points to less points
    sorted_tls = sorted(tl_agg.items(), key=lambda kv: (kv[1]["points"], kv[1]["proposed"]), reverse=True)[:12]
    tl_depts = sorted({
        (r.get('department_name') or r.get('line') or '').strip()
        for r in scoped
        if (r.get('department_name') or r.get('line') or '').strip()
    })

    dept_label = "All Departments"
    if is_admin and selected_depts:
        dept_label = selected_depts[0] if len(selected_depts) == 1 else f"{len(selected_depts)} Departments"
    elif not is_admin:
        dept_label = viewer_dept or 'My Department'

    return jsonify({
        "is_admin": is_admin,
        "viewer_department": dept_label,
        "departments": all_depts if is_admin else ([viewer_dept] if viewer_dept else []),
        "months": all_months,
        "tl_departments": tl_depts,
        "total_records": len(scoped),
        "monthly_trend": {
            "labels": sorted_months,
            "counts": [month_counts[m] for m in sorted_months]
        },
        "monthly_avg_points": {
            "labels": sorted_months,
            "avg_points": [
                round(month_approved_points.get(m, 0) / month_approved_counts[m], 1)
                if month_approved_counts.get(m, 0) > 0 else 0.0
                for m in sorted_months
            ],
            "total_points": [month_approved_points.get(m, 0) for m in sorted_months],
            "completed_count": [month_approved_counts.get(m, 0) for m in sorted_months]
        },
        "monthly_details": month_details,
        "top_points": {
            "labels": top_points_labels,
            "points": top_points_vals
        },
        "dept_breakdown": {
            "labels": [k for k, _ in sorted_depts],
            "proposed": [v["proposed"] for _, v in sorted_depts],
            "approved": [v["approved"] for _, v in sorted_depts]
        },
        "tl_breakdown": {
            "labels": [k for k, _ in sorted_tls],
            "proposed": [v["proposed"] for _, v in sorted_tls],
            "approved": [v["approved"] for _, v in sorted_tls],
            "points": [v["points"] for _, v in sorted_tls]
        },
        "dept_scores": {
            "labels": [k for k, _ in sorted_dept_scores],
            "total_points": [v["approved_points"] for _, v in sorted_dept_scores],
            "avg_points": [round(v["approved_points"] / v["approved"], 1) if v["approved"] > 0 else 0.0 for _, v in sorted_dept_scores]
        },
        "dept_scores_monthly": {
            "months": sorted_months,
            "datasets": dept_scores_monthly_datasets
        }
    })

# ==========================================
# TRAINING ATTENDANCE ENDPOINTS (Mark & Track)
# ==========================================
@batches_kaizen_bp.route('/api/attendance', methods=['GET', 'POST'])
def manage_attendance():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    if request.method == 'POST':
        # Authority Check: Only TPS Admin (TPS_COORDINATOR, TPS_OFFICE, or TRAINER) can mark attendance
        auth_role = request.headers.get('X-User-Role')
        auth_emp_no = request.headers.get('X-User-Emp-No')
        
        data = request.get_json(silent=True) or {}
        if isinstance(data, dict):
            auth_role = auth_role or data.get('user_role')
            auth_emp_no = auth_emp_no or data.get('user_emp_no')
        elif isinstance(data, list) and data and isinstance(data[0], dict):
            auth_role = auth_role or data[0].get('user_role')
            auth_emp_no = auth_emp_no or data[0].get('user_emp_no')

        marked_by_name = 'TPS Coordinator'
        if auth_emp_no:
            arow = cursor.execute('SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (str(auth_emp_no).upper(),)).fetchone()
            if arow:
                auth_role = arow['hierarchy_role'] if isinstance(arow, dict) else arow[1]
                marked_by_name = arow['name'] if isinstance(arow, dict) else arow[0]

        if not is_tps_admin_user(auth_role, auth_emp_no):
            conn.close()
            return jsonify({
                "success": False,
                "error": "Access Denied: Only TPS Coordinator has permission to mark or update training attendance."
            }), 403

        items = data if isinstance(data, list) else [data]
        updated_ids = []
        now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        for item in items:
            att_id = item.get('id')
            batch_id = item.get('batch_id')
            emp_id = item.get('emp_id')
            status = item.get('status', 'Present')
            remarks = item.get('remarks', '')
            session_date = item.get('session_date')

            if att_id:
                cursor.execute('''
                    UPDATE training_attendance
                    SET status = ?, remarks = ?, marked_by = ?, marked_at = ?
                    WHERE id = ?
                ''', (status, remarks, marked_by_name, now_iso, att_id))
                updated_ids.append(att_id)
            elif batch_id and emp_id and session_date:
                b_where, b_params = _batch_filter_clause(cursor, batch_id)
                existing = cursor.execute(f'''
                    SELECT id FROM training_attendance
                    WHERE {b_where} AND emp_id = ? AND session_date = ?
                ''', b_params + [emp_id, session_date]).fetchone()
                if existing:
                    ex_id = existing['id'] if isinstance(existing, dict) else existing[0]
                    cursor.execute('''
                        UPDATE training_attendance
                        SET status = ?, remarks = ?, marked_by = ?, marked_at = ?
                        WHERE id = ?
                    ''', (status, remarks, marked_by_name, now_iso, ex_id))
                    updated_ids.append(ex_id)
                else:
                    emp = cursor.execute('SELECT emp_no, name, working_area FROM employees WHERE id = ?', (emp_id,)).fetchone()
                    batch = _get_batch_row(cursor, batch_id)
                    e_no = (emp['emp_no'] if isinstance(emp, dict) else emp[0]) if emp else ''
                    e_name = (emp['name'] if isinstance(emp, dict) else emp[1]) if emp else ''
                    e_dept = (emp['working_area'] if isinstance(emp, dict) else emp[2]) if emp else 'GD'
                    b_id = batch['id'] if batch else (int(batch_id) if str(batch_id).isdigit() else None)
                    b_code = batch['batch_code'] if batch else str(batch_id)
                    cursor.execute('''
                        INSERT INTO training_attendance (
                            batch_id, batch_code, emp_id, emp_no, emp_name, department,
                            session_date, session_topic, status, marked_by, marked_at, remarks
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ''', (b_id, b_code, emp_id, e_no, e_name, e_dept, session_date, item.get('session_topic', 'Training Session'), status, marked_by_name, now_iso, remarks))
                    if cursor.lastrowid:
                        updated_ids.append(cursor.lastrowid)

        conn.commit()
        conn.close()
        return jsonify({"success": True, "updated_ids": updated_ids})

    # GET: Query attendance
    batch_id = request.args.get('batch_id')
    session_date = request.args.get('session_date')
    emp_no = request.args.get('emp_no')
    viewer_emp_no = request.args.get('viewer_emp_no')
    viewer_role = request.args.get('viewer_role')

    query = 'SELECT * FROM training_attendance WHERE 1=1'
    params = []

    if batch_id and batch_id != 'ALL':
        b_where, b_params = _batch_filter_clause(cursor, batch_id)
        query += f' AND {b_where}'
        params.extend(b_params)
    if session_date:
        query += ' AND session_date = ?'
        params.append(session_date)
    if emp_no:
        query += ' AND UPPER(emp_no) = ?'
        params.append(emp_no.upper())
    elif viewer_role in ['AE', 'WT'] and viewer_emp_no:
        query += ' AND UPPER(emp_no) = ?'
        params.append(viewer_emp_no.upper())
    elif viewer_role in ['TL', 'GL', 'AM', 'DM', 'Manager'] and viewer_emp_no and not is_tps_admin_user(viewer_role, viewer_emp_no):
        sub_nos = get_subordinate_emp_nos(cursor, viewer_emp_no)
        allowed = [viewer_emp_no] + sub_nos
        placeholders = ','.join(['?'] * len(allowed))
        query += f' AND emp_no IN ({placeholders})'
        params.extend(allowed)

    query += ' ORDER BY session_date DESC, emp_name ASC'
    rows = cursor.execute(query, params).fetchall()
    results = [dict(r) for r in rows]
    conn.close()
    return jsonify(results)

@batches_kaizen_bp.route('/api/attendance/summary')
def get_attendance_summary():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    batch_param = request.args.get('batch_id', '')
    viewer_emp_no = request.args.get('viewer_emp_no')
    viewer_role = request.args.get('viewer_role')

    b_where, b_params = _batch_filter_clause(cursor, batch_param)

    # Candidate-wise summary for batch
    rows = cursor.execute(f'''
        SELECT emp_id, emp_no, emp_name, department,
               COUNT(*) as total_sessions,
               SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END) as attended_sessions,
               SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END) as absent_sessions
        FROM training_attendance
        WHERE {b_where}
        GROUP BY emp_id, emp_no, emp_name, department
        ORDER BY emp_name ASC
    ''', b_params).fetchall()

    candidates = []
    for r in rows:
        d = dict(r)
        pct = round((d['attended_sessions'] / d['total_sessions'] * 100), 1) if d['total_sessions'] > 0 else 0.0
        d['attendance_pct'] = pct
        d['is_eligible'] = pct >= 80.0
        candidates.append(d)

    # Role-based filtering of candidate summary
    if viewer_role in ['AE', 'WT'] and viewer_emp_no:
        candidates = [c for c in candidates if c['emp_no'].upper() == viewer_emp_no.upper()]
    elif viewer_role in ['TL', 'GL', 'AM', 'DM', 'Manager'] and viewer_emp_no and not is_tps_admin_user(viewer_role, viewer_emp_no):
        sub_nos = get_subordinate_emp_nos(cursor, viewer_emp_no)
        allowed = [viewer_emp_no.upper()] + [s.upper() for s in sub_nos]
        candidates = [c for c in candidates if c['emp_no'].upper() in allowed]

    filtered_present = sum(c['attended_sessions'] for c in candidates)
    filtered_records = sum(c['total_sessions'] for c in candidates)
    overall_pct = round((filtered_present / filtered_records * 100), 1) if filtered_records > 0 else 0.0

    # List of unique session dates for batch
    session_rows = cursor.execute(f'''
        SELECT DISTINCT session_date, session_topic 
        FROM training_attendance 
        WHERE {b_where}
        ORDER BY session_date ASC
    ''', b_params).fetchall()
    sessions = [dict(s) for s in session_rows]

    conn.close()
    return jsonify({
        "batch_id": batch_param,
        "overall_attendance_pct": overall_pct,
        "total_enrolled": len(candidates),
        "eligible_count": sum(1 for c in candidates if c['is_eligible']),
        "sessions": sessions,
        "candidates": candidates
    })


@batches_kaizen_bp.route('/api/digests/run', methods=['POST'])
def run_progress_digest_endpoint():
    """
    Admin-only manual trigger / preview endpoint for Monthly (Managers & Coordinator)
    and Bi-Weekly (GL Level) competency progress digest emails.
    """
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    data = request.get_json(silent=True) or {}
    auth_role = request.headers.get('X-User-Role') or data.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or data.get('user_emp_no')
    if auth_emp_no:
        ar = cursor.execute(
            'SELECT hierarchy_role FROM employees WHERE UPPER(emp_no) = ?',
            (str(auth_emp_no).strip().upper(),)
        ).fetchone()
        if ar:
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[0]
    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied: Only TPS Coordinator or Trainer can run progress digests."}), 403

    scope = str(data.get('scope') or 'monthly').strip().lower()
    dry_run = bool(data.get('dry_run', False))
    include_empty = bool(data.get('include_empty', False))
    now_dt = datetime.now()
    cur_start = now_dt.replace(day=1).strftime('%Y-%m-%d')
    cur_end = now_dt.strftime('%Y-%m-%d')
    default_start = data.get('start_date') or cur_start
    default_end = data.get('end_date') or cur_end
    default_label = data.get('period_label') or now_dt.strftime('%b %Y')

    scopes = ['monthly', 'gl_biweekly'] if scope == 'all' else [scope]
    results = []
    for sc in scopes:
        if sc not in ('monthly', 'gl_biweekly'):
            continue
        win = {
            "scope": sc,
            "period_key": data.get('period_key') or f"MANUAL:{sc}:{default_start}_{default_end}",
            "period_label": default_label,
            "start_date": default_start,
            "end_date": default_end,
            "cadence_label": "Monthly Progress Summary" if sc == 'monthly' else "Bi-Weekly Team Progress Update",
        }
        results.append(dispatch_progress_digest(conn, win, dry_run=dry_run, include_empty=include_empty))
    conn.close()
    return jsonify({"success": True, "results": results})


def _parse_kvp_nums(vp_raw):
    kvp_nums = []
    for token in str(vp_raw or '').replace('#', ' ').replace(',', ' ').split():
        if token.isdigit() and 1 <= int(token) <= 21 and int(token) not in kvp_nums:
            kvp_nums.append(int(token))
    return sorted(kvp_nums)


def _komarigoto_to_challenge_row(kd, sno):
    """Maps a logged komarigoto record into a Presentation Board row (autofilling only Challenge, Category, and 21 KVP)."""
    cat_str = str(kd.get('category') or '').strip().upper()
    return {
        "sno": sno,
        "komarigoto_id": kd.get('id'),
        "challenge": kd.get('challenge') or '',
        "challenge_33": kd.get('challenge') or '',
        "cat": {k: (k == cat_str) for k in ("S", "E", "Q", "P", "C")},
        "target": "",
        "actual": "",
        "impact": "",
        "priority": sno,
        "kvps": _parse_kvp_nums(kd.get('viewpoints_21')),
        "countermeasure": "",
        "feasible_p": False,
        "feasible_o": False,
        "unfeasible_reason": "",
        "cm_impact": "",
        "cm_priority": 1,
        "timeline": {},
        "remarks": "",
    }


def _resolve_board_trainer(cursor, emp_id):
    """Resolves the trainer employee (name, emp_no, email) for an associate's presentation board."""
    batch_row = cursor.execute('''
        SELECT tb.batch_code, tb.batch_name, tb.category, tb.start_date, tb.end_date, tb.trainer_name
        FROM batch_enrollments be
        LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)
        WHERE be.emp_id = ?
        ORDER BY be.id DESC LIMIT 1
    ''', (emp_id,)).fetchone()
    b_dict = dict(batch_row) if batch_row else {}
    batch_info = (
        f"{b_dict.get('batch_code') or ''} — {b_dict.get('batch_name') or b_dict.get('category') or 'TPS Program'}"
        if b_dict else "TPS Program"
    )
    trainer_name_raw = str(b_dict.get('trainer_name') or '').strip()
    if trainer_name_raw:
        tr_row = cursor.execute(
            "SELECT emp_no, name, email FROM employees WHERE UPPER(TRIM(name)) = ? OR UPPER(TRIM(emp_no)) = ? LIMIT 1",
            (trainer_name_raw.upper(), trainer_name_raw.upper())
        ).fetchone()
        if not tr_row:
            tr_row = cursor.execute(
                "SELECT emp_no, name, email FROM employees WHERE UPPER(name) LIKE ? AND email IS NOT NULL AND email != '' LIMIT 1",
                (f"%{trainer_name_raw.upper()}%",)
            ).fetchone()
        if tr_row:
            td = dict(tr_row)
            return td.get('emp_no') or '', td.get('name') or trainer_name_raw, str(td.get('email') or '').strip(), batch_info

    # Fallback: pick first TRAINER / TPS_COORDINATOR / TPS_OFFICE with a valid email
    admin_ph = ','.join(['?'] * len(ADMIN_ROLES))
    fallback = cursor.execute(
        f"SELECT emp_no, name, email FROM employees WHERE UPPER(hierarchy_role) IN ({admin_ph}) AND email IS NOT NULL AND email != '' ORDER BY CASE WHEN UPPER(hierarchy_role)='TRAINER' THEN 0 ELSE 1 END, id ASC LIMIT 1",
        list(ADMIN_ROLES)
    ).fetchone()
    if fallback:
        fd = dict(fallback)
        return fd.get('emp_no') or '', fd.get('name') or 'TPS Trainer', str(fd.get('email') or '').strip(), batch_info

    # Last fallback: admin emp_nos
    eno_ph = ','.join(['?'] * len(ADMIN_EMP_NOS))
    fb2 = cursor.execute(
        f"SELECT emp_no, name, email FROM employees WHERE UPPER(emp_no) IN ({eno_ph}) AND email IS NOT NULL AND email != '' LIMIT 1",
        list(ADMIN_EMP_NOS)
    ).fetchone()
    if fb2:
        fd2 = dict(fb2)
        return fd2.get('emp_no') or '', fd2.get('name') or 'TPS Trainer', str(fd2.get('email') or '').strip(), batch_info

    return '', trainer_name_raw or 'TPS Trainer', '', batch_info


def _merge_logged_problems_into_board(cursor, emp_id, board_obj):
    """
    Merges newly logged komarigoto records into an existing saved board without overwriting
    existing manual entries. Autofills only:
      - Step 2 (3.1): challenge, category (S/E/Q/P/C)
      - Step 3 (3.2 & 3.3): challenge_33, kvps
    Returns (board_obj, synced_new_count).
    """
    k_rows = [dict(r) for r in cursor.execute('SELECT * FROM komarigoto WHERE emp_id = ? ORDER BY id ASC', (emp_id,)).fetchall()]
    challenges = board_obj.get('challenges')
    if not isinstance(challenges, list):
        challenges = []

    if not k_rows:
        if not challenges:
            challenges.append(_komarigoto_to_challenge_row({}, 1))
        board_obj['challenges'] = challenges
        return board_obj, 0

    existing_kom_ids = {c.get('komarigoto_id') for c in challenges if c.get('komarigoto_id') is not None}
    existing_texts = {str(c.get('challenge') or '').strip().lower() for c in challenges if str(c.get('challenge') or '').strip()}
    # Drop a single blank placeholder row if real logged problems exist
    if len(challenges) == 1 and not str(challenges[0].get('challenge') or '').strip() and not str(challenges[0].get('challenge_33') or '').strip() and not str(challenges[0].get('countermeasure') or '').strip():
        challenges = []

    synced_new = 0
    for kd in k_rows:
        kid = kd.get('id')
        ch_txt = str(kd.get('challenge') or '').strip()
        if kid in existing_kom_ids:
            continue
        if ch_txt and ch_txt.lower() in existing_texts:
            # Attach komarigoto_id and backfill blank challenge_33 / kvps without overwriting manual edits
            for c in challenges:
                if str(c.get('challenge') or '').strip().lower() == ch_txt.lower():
                    c['komarigoto_id'] = kid
                    if not str(c.get('challenge_33') or '').strip():
                        c['challenge_33'] = kd.get('challenge') or ''
                    if not (c.get('kvps') or []):
                        c['kvps'] = _parse_kvp_nums(kd.get('viewpoints_21'))
                    existing_kom_ids.add(kid)
                    break
            continue
        challenges.append(_komarigoto_to_challenge_row(kd, len(challenges) + 1))
        existing_kom_ids.add(kid)
        if ch_txt:
            existing_texts.add(ch_txt.lower())
        synced_new += 1

    # Ensure existing rows have numeric sequential sno
    for idx, c in enumerate(challenges):
        c['sno'] = idx + 1
    board_obj['challenges'] = challenges
    return board_obj, synced_new


def _build_default_presentation_board(cursor, emp_row):
    """Creates a pre-filled Action Learning Board payload from batch & komarigoto history."""
    emp = dict(emp_row)
    emp_id = emp.get('id')
    emp_no = emp.get('emp_no') or ''
    emp_name = emp.get('name') or ''
    role = emp.get('hierarchy_role') or ''
    area = emp.get('working_area') or ''

    batch_row = cursor.execute('''
        SELECT tb.batch_code, tb.batch_name, tb.category, tb.start_date, tb.end_date, tb.trainer_name, tb.venue
        FROM batch_enrollments be
        LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)
        WHERE be.emp_id = ?
        ORDER BY be.id DESC LIMIT 1
    ''', (emp_id,)).fetchone()
    b_dict = dict(batch_row) if batch_row else {}
    batch_txt = (
        f"{b_dict.get('batch_code') or ''} — {b_dict.get('batch_name') or b_dict.get('category') or 'TPS Program'}"
        f" ({b_dict.get('start_date') or 'TBD'} to {b_dict.get('end_date') or 'TBD'})"
        if b_dict else "Not yet enrolled in a batch"
    )
    trainer_txt = (
        f"{b_dict.get('trainer_name') or emp.get('boss_name') or 'TIEI TPS Trainer'}"
        f"{' / ' + b_dict.get('venue') if b_dict.get('venue') else ''}"
    )

    k_rows = cursor.execute('SELECT * FROM komarigoto WHERE emp_id = ? ORDER BY id ASC', (emp_id,)).fetchall()
    challenges = [_komarigoto_to_challenge_row(dict(kr), idx + 1) for idx, kr in enumerate(k_rows)]
    if not challenges:
        challenges.append(_komarigoto_to_challenge_row({}, 1))

    return {
        "training_associate": f"{emp_name} (#{emp_no}) — {role}{', ' + area if area else ''}",
        "training_batch": batch_txt,
        "training_trainer": trainer_txt,
        "classroom_summary": "",
        "revision": f"Rev 01 ({datetime.now().strftime('%Y-%m-%d')})",
        "action_learning_flow": (
            "1. Line observations & listing of Komarigoto\n"
            "2. Worksite observation using 21 KVP\n"
            "3. Countermeasures & P/O feasibility check\n"
            "4. Implementation, Evaluation & PDCA\n"
            "5. Internal Jishuken 1 & 2 -> Board Presentation"
        ),
        "challenges": challenges,
        "outlook_impl": [{"sno": 1, "learning": "", "observation": ""}],
        "outlook_j2": [{"sno": 1, "learning": "", "observation": ""}],
        "eval_3m": "",
        "eval_kvp": "",
        "eval_37": "",
        "eval_38": "",
        "eval_39": "",
    }


@batches_kaizen_bp.route('/api/presentation_board', methods=['GET', 'POST'])
def manage_presentation_board():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    if request.method == 'GET':
        viewer_no = str(request.args.get('viewer_emp_no') or request.args.get('supervisor') or '').strip()
        target_emp_id = request.args.get('emp_id')
        target_emp_no = str(request.args.get('emp_no') or '').strip()

        viewer_row = None
        if viewer_no:
            vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
            viewer_row = dict(vr) if vr else None
        is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

        roles_ph = ','.join(['?'] * len(TPS_ELIGIBLE_ROLES))
        if is_admin:
            assoc_rows = cursor.execute(
                f"SELECT id, emp_no, name, hierarchy_role, working_area FROM employees WHERE hierarchy_role IN ({roles_ph}) ORDER BY name ASC",
                list(TPS_ELIGIBLE_ROLES)
            ).fetchall()
        elif viewer_row:
            allowed_nos = [viewer_row['emp_no']] + get_subordinate_emp_nos(cursor, viewer_row['emp_no'])
            al_ph = ','.join(['?'] * len(allowed_nos))
            assoc_rows = cursor.execute(
                f"SELECT id, emp_no, name, hierarchy_role, working_area FROM employees WHERE emp_no IN ({al_ph}) AND hierarchy_role IN ({roles_ph}) ORDER BY name ASC",
                allowed_nos + list(TPS_ELIGIBLE_ROLES)
            ).fetchall()
        else:
            assoc_rows = []
        associates = [dict(r) for r in assoc_rows]

        pb_meta_rows = cursor.execute(
            """SELECT emp_id, emp_no, emp_name, COALESCE(workflow_status, 'Draft') AS workflow_status,
                      submitted_to_manager_at, submitted_to_trainer_at
               FROM presentation_boards"""
        ).fetchall()
        pb_meta_by_eid = {dict(r)['emp_id']: dict(r) for r in pb_meta_rows}
        pending_manager_reviews = []
        pending_trainer_reviews = []
        viewer_sub_set = set(get_subordinate_emp_nos(cursor, viewer_row['emp_no'])) if (viewer_row and not is_admin) else set()
        for a in associates:
            pm = pb_meta_by_eid.get(a['id'])
            a['has_saved_board'] = pm is not None
            a['workflow_status'] = pm.get('workflow_status', 'Draft') if pm else 'Draft'
            if pm and pm.get('workflow_status') == 'Pending Manager Review':
                if is_admin or a['emp_no'] in viewer_sub_set:
                    pending_manager_reviews.append({
                        "emp_id": a['id'],
                        "emp_no": a['emp_no'],
                        "emp_name": a['name'],
                        "working_area": a.get('working_area') or '',
                        "submitted_at": pm.get('submitted_to_manager_at') or '',
                    })
            if is_admin and pm and pm.get('workflow_status') == 'Pending Trainer Review':
                pending_trainer_reviews.append({
                    "emp_id": a['id'],
                    "emp_no": a['emp_no'],
                    "emp_name": a['name'],
                    "working_area": a.get('working_area') or '',
                    "submitted_at": pm.get('submitted_to_trainer_at') or '',
                })

        target_row = None
        if target_emp_id and str(target_emp_id).isdigit():
            tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
            target_row = dict(tr) if tr else None
        elif target_emp_no:
            tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
            target_row = dict(tr) if tr else None
        elif viewer_row and str(viewer_row.get('hierarchy_role') or '') in TPS_ELIGIBLE_ROLES:
            target_row = viewer_row
        elif associates:
            tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (associates[0]['id'],)).fetchone()
            target_row = dict(tr) if tr else None

        if not target_row:
            conn.close()
            return jsonify({
                "success": True,
                "target_emp": None,
                "associates": associates,
                "can_edit_associate_sheets": is_admin,
                "can_edit_trainer_eval": is_admin,
                "board": None,
            })

        # Enforce access scope
        if not is_admin and viewer_row:
            allowed_set = {viewer_row['emp_no']} | set(get_subordinate_emp_nos(cursor, viewer_row['emp_no']))
            if target_row['emp_no'] not in allowed_set:
                conn.close()
                return jsonify({"success": False, "error": "Access Denied to this associate's Presentation Board."}), 403

        pb_row = cursor.execute(
            'SELECT * FROM presentation_boards WHERE emp_id = ?',
            (target_row['id'],)
        ).fetchone()

        saved_at = None
        updated_by = None
        workflow_status = 'Draft'
        submitted_to_manager_at = None
        submitted_to_manager_by = None
        manager_name = None
        manager_approved_at = None
        manager_approved_by = None
        manager_remarks = None
        manager_remarks_at = None
        submitted_to_trainer_at = None
        submitted_to_trainer_by = None
        trainer_name = None
        trainer_submitted_at = None
        trainer_submitted_by = None
        synced_new_count = 0

        if pb_row:
            pb = dict(pb_row)
            saved_at = pb.get('updated_at')
            updated_by = pb.get('updated_by')
            workflow_status = pb.get('workflow_status') or 'Draft'
            submitted_to_manager_at = pb.get('submitted_to_manager_at')
            submitted_to_manager_by = pb.get('submitted_to_manager_by')
            manager_name = pb.get('manager_name')
            manager_approved_at = pb.get('manager_approved_at')
            manager_approved_by = pb.get('manager_approved_by')
            manager_remarks = pb.get('manager_remarks')
            manager_remarks_at = pb.get('manager_remarks_at')
            submitted_to_trainer_at = pb.get('submitted_to_trainer_at')
            submitted_to_trainer_by = pb.get('submitted_to_trainer_by')
            trainer_name = pb.get('trainer_name')
            trainer_submitted_at = pb.get('trainer_submitted_at')
            trainer_submitted_by = pb.get('trainer_submitted_by')
            try:
                board_obj = json.loads(pb.get('board_json') or '{}')
            except Exception:
                board_obj = {}
            default_obj = _build_default_presentation_board(cursor, target_row)
            for k, v in default_obj.items():
                if k not in board_obj or board_obj[k] is None:
                    board_obj[k] = v
            board_obj, synced_new_count = _merge_logged_problems_into_board(cursor, target_row['id'], board_obj)
        else:
            board_obj = _build_default_presentation_board(cursor, target_row)

        is_owner = (viewer_row is not None and str(viewer_row.get('emp_no') or '').upper() == str(target_row.get('emp_no') or '').upper())
        can_manager_approve = (not is_owner) and (
            is_admin or (
                viewer_row is not None
                and target_row['emp_no'] in viewer_sub_set
            )
        )

        conn.close()
        return jsonify({
            "success": True,
            "target_emp": {
                "id": target_row['id'],
                "emp_no": target_row['emp_no'],
                "name": target_row['name'],
                "hierarchy_role": target_row.get('hierarchy_role'),
                "working_area": target_row.get('working_area'),
            },
            "associates": associates,
            "pending_manager_reviews": pending_manager_reviews,
            "pending_trainer_reviews": pending_trainer_reviews,
            "is_owner": is_owner,
            "is_trainer_admin": is_admin,
            "is_manager_reviewer": (not is_owner) and (not is_admin) and can_manager_approve,
            "can_edit_associate_sheets": is_owner,
            "can_manager_approve": can_manager_approve,
            "can_edit_trainer_eval": is_admin,
            "workflow_status": workflow_status,
            "submitted_to_manager_at": submitted_to_manager_at,
            "submitted_to_manager_by": submitted_to_manager_by,
            "manager_name": manager_name,
            "manager_approved_at": manager_approved_at,
            "manager_approved_by": manager_approved_by,
            "manager_remarks": manager_remarks,
            "manager_remarks_at": manager_remarks_at,
            "submitted_to_trainer_at": submitted_to_trainer_at,
            "submitted_to_trainer_by": submitted_to_trainer_by,
            "trainer_name": trainer_name,
            "trainer_submitted_at": trainer_submitted_at,
            "trainer_submitted_by": trainer_submitted_by,
            "synced_new_problems": synced_new_count,
            "saved_at": saved_at,
            "updated_by": updated_by,
            "board": board_obj,
        })

    # POST save
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    board_payload = data.get('board')
    if not isinstance(board_payload, dict):
        conn.close()
        return jsonify({"success": False, "error": "Invalid board payload."}), 400

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    if not is_admin:
        if not viewer_row:
            conn.close()
            return jsonify({"success": False, "error": "Authentication required."}), 403
        if str(viewer_row.get('emp_no') or '').upper() != str(target_row.get('emp_no') or '').upper():
            conn.close()
            return jsonify({"success": False, "error": "Only the associate can edit Steps 1–5."}), 403

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    if is_admin and existing:
        # Trainer / Admin cannot overwrite employee's Steps 1-5; update only the 5 evaluation fields
        try:
            merged_admin = json.loads(dict(existing).get('board_json') or '{}')
        except Exception:
            merged_admin = _build_default_presentation_board(cursor, target_row)
        for ef in ('eval_3m', 'eval_kvp', 'eval_37', 'eval_38', 'eval_39'):
            if ef in board_payload:
                merged_admin[ef] = board_payload.get(ef, '')
        board_payload = merged_admin
    elif not is_admin:
        # Preserve Trainer/Master Trainer evaluation fields when edited by associate
        prev_eval = {}
        if existing:
            try:
                prev_eval = json.loads(dict(existing).get('board_json') or '{}')
            except Exception:
                prev_eval = {}
        for ef in ('eval_3m', 'eval_kvp', 'eval_37', 'eval_38', 'eval_39'):
            board_payload[ef] = prev_eval.get(ef, '')

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    updater = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or target_row['emp_no'])
    board_str = json.dumps(board_payload, ensure_ascii=False)

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET emp_no = ?, emp_name = ?, board_json = ?, updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (target_row['emp_no'], target_row['name'], board_str, updater, now_str, target_row['id']))
    else:
        cursor.execute('''
            INSERT INTO presentation_boards (emp_id, emp_no, emp_name, board_json, updated_by, updated_at, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], board_str, updater, now_str, now_str))

    has_non_empty_challenge = any(
        str(c.get('challenge') or '').strip()
        for c in (board_payload.get('challenges') or [])
    )
    if has_non_empty_challenge:
        cursor.execute('UPDATE employees SET assignment_status = 2 WHERE id = ? AND assignment_status < 2', (target_row['id'],))

    conn.commit()
    conn.close()
    return jsonify({"success": True, "saved_at": now_str, "updated_by": updater})


def _resolve_board_manager(cursor, target_row):
    """Walks reports_to_emp_no to find the associate's reporting Manager (with email)."""
    visited = {str(target_row.get('emp_no') or '').strip().upper()}
    cur_boss = str(target_row.get('reports_to_emp_no') or '').strip().upper()
    first_mgr = None
    while cur_boss and cur_boss not in visited:
        visited.add(cur_boss)
        cands = [cur_boss]
        if cur_boss.isdigit():
            cands.extend([cur_boss.lstrip('0') or '0', cur_boss.zfill(5)])
        ph = ','.join(['?'] * len(cands))
        row = cursor.execute(
            f"SELECT emp_no, name, email, reports_to_emp_no FROM employees WHERE UPPER(emp_no) IN ({ph}) LIMIT 1",
            cands
        ).fetchone()
        if not row:
            break
        rd = dict(row)
        if first_mgr is None:
            first_mgr = rd
        if str(rd.get('email') or '').strip() and '@' in str(rd.get('email')):
            return rd.get('emp_no') or '', rd.get('name') or 'Manager', str(rd.get('email')).strip()
        cur_boss = str(rd.get('reports_to_emp_no') or '').strip().upper()
    if first_mgr:
        return first_mgr.get('emp_no') or '', first_mgr.get('name') or 'Manager', str(first_mgr.get('email') or '').strip()
    return '', 'Reporting Manager', ''


@batches_kaizen_bp.route('/api/presentation_board/send_to_manager', methods=['POST'])
def send_presentation_board_to_manager():
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    board_payload = data.get('board')

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    if not is_admin:
        if not viewer_row:
            conn.close()
            return jsonify({"success": False, "error": "Authentication required."}), 403
        allowed_set = {viewer_row['emp_no']} | set(get_subordinate_emp_nos(cursor, viewer_row['emp_no']))
        if target_row['emp_no'] not in allowed_set:
            conn.close()
            return jsonify({"success": False, "error": "Access Denied."}), 403

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    if not isinstance(board_payload, dict):
        if existing:
            try:
                board_payload = json.loads(dict(existing).get('board_json') or '{}')
            except Exception:
                board_payload = {}
        else:
            board_payload = _build_default_presentation_board(cursor, target_row)

    if not is_admin and existing:
        try:
            prev_eval = json.loads(dict(existing).get('board_json') or '{}')
        except Exception:
            prev_eval = {}
        for ef in ('eval_3m', 'eval_kvp', 'eval_37', 'eval_38', 'eval_39'):
            board_payload[ef] = prev_eval.get(ef, '')

    mgr_emp_no, mgr_name, mgr_email = _resolve_board_manager(cursor, target_row)
    _, _, _, batch_info = _resolve_board_trainer(cursor, target_row['id'])
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or target_row['emp_no'])
    board_str = json.dumps(board_payload, ensure_ascii=False)

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET emp_no = ?, emp_name = ?, board_json = ?,
                workflow_status = 'Pending Manager Review',
                submitted_to_manager_at = ?, submitted_to_manager_by = ?,
                manager_emp_no = ?, manager_name = ?,
                updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (target_row['emp_no'], target_row['name'], board_str, now_str, actor, mgr_emp_no, mgr_name, actor, now_str, target_row['id']))
    else:
        cursor.execute('''
            INSERT INTO presentation_boards (
                emp_id, emp_no, emp_name, board_json,
                workflow_status, submitted_to_manager_at, submitted_to_manager_by,
                manager_emp_no, manager_name,
                updated_by, updated_at, created_at
            ) VALUES (?, ?, ?, ?, 'Pending Manager Review', ?, ?, ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], board_str, now_str, actor, mgr_emp_no, mgr_name, actor, now_str, now_str))

    conn.commit()
    mail_result = send_presentation_board_email(
        conn,
        target_row,
        mail_type="submitted_to_manager",
        recipient_email=mgr_email,
        recipient_name=mgr_name,
        actor_name=actor,
        batch_info=batch_info,
    )
    conn.close()
    return jsonify({
        "success": True,
        "workflow_status": "Pending Manager Review",
        "submitted_to_manager_at": now_str,
        "submitted_to_manager_by": actor,
        "manager_name": mgr_name,
        "saved_at": now_str,
        "email_result": mail_result,
        "message": f"Sent to Manager ({mgr_name}) for review. {mail_result.get('message', '')}".strip(),
    })


@batches_kaizen_bp.route('/api/presentation_board/manager_approve', methods=['POST'])
def manager_approve_presentation_board():
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    board_payload = data.get('board')

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    viewer_sub_set = set(get_subordinate_emp_nos(cursor, viewer_row['emp_no'])) if viewer_row else set()
    can_approve = is_admin or (
        viewer_row is not None
        and target_row['emp_no'] in viewer_sub_set
        and viewer_row['emp_no'] != target_row['emp_no']
    )
    if not can_approve:
        conn.close()
        return jsonify({"success": False, "error": "Only the reporting Manager or TPS Coordinator can approve Steps 1–5."}), 403

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    # Manager is read-only on employee's Steps 1-5: preserve existing board_json
    if existing:
        board_str = dict(existing).get('board_json') or '{}'
    elif isinstance(board_payload, dict):
        board_str = json.dumps(board_payload, ensure_ascii=False)
    else:
        board_str = json.dumps(_build_default_presentation_board(cursor, target_row), ensure_ascii=False)

    manager_remarks = str(data.get('manager_remarks') or '').strip()
    if not manager_remarks:
        conn.close()
        return jsonify({"success": False, "error": "Manager remarks are mandatory before approving."}), 400
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or 'Manager')

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET emp_no = ?, emp_name = ?, board_json = ?,
                workflow_status = 'Manager Approved',
                manager_approved_at = ?, manager_approved_by = ?,
                manager_remarks = ?,
                manager_remarks_at = ?,
                updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (target_row['emp_no'], target_row['name'], board_str, now_str, actor, manager_remarks, now_str, actor, now_str, target_row['id']))
    else:
        cursor.execute('''
            INSERT INTO presentation_boards (
                emp_id, emp_no, emp_name, board_json,
                workflow_status, manager_approved_at, manager_approved_by,
                manager_remarks, manager_remarks_at,
                updated_by, updated_at, created_at
            ) VALUES (?, ?, ?, ?, 'Manager Approved', ?, ?, ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], board_str, now_str, actor, manager_remarks, now_str, actor, now_str, now_str))

    _, _, _, batch_info = _resolve_board_trainer(cursor, target_row['id'])
    conn.commit()
    mail_result = send_presentation_board_email(
        conn,
        target_row,
        mail_type="manager_approved",
        recipient_email=str(target_row.get('email') or '').strip(),
        recipient_name=target_row.get('name') or 'Associate',
        actor_name=actor,
        batch_info=batch_info,
        remarks=manager_remarks,
    )
    conn.close()
    return jsonify({
        "success": True,
        "workflow_status": "Manager Approved",
        "manager_approved_at": now_str,
        "manager_approved_by": actor,
        "manager_remarks": manager_remarks,
        "manager_remarks_at": now_str,
        "saved_at": now_str,
        "email_result": mail_result,
        "message": f"Approved by Manager ({actor}). Alert sent to {target_row['name']} with your remarks. {mail_result.get('message', '')}".strip(),
    })


@batches_kaizen_bp.route('/api/presentation_board/manager_return', methods=['POST'])
def manager_return_presentation_board():
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    manager_remarks = str(data.get('manager_remarks') or '').strip()

    if not manager_remarks:
        return jsonify({"success": False, "error": "Please enter remarks before sending back to the employee."}), 400

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    viewer_sub_set = set(get_subordinate_emp_nos(cursor, viewer_row['emp_no'])) if viewer_row else set()
    can_review = is_admin or (
        viewer_row is not None
        and target_row['emp_no'] in viewer_sub_set
        and viewer_row['emp_no'] != target_row['emp_no']
    )
    if not can_review:
        conn.close()
        return jsonify({"success": False, "error": "Only the reporting Manager or TPS Coordinator can return remarks."}), 403

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or 'Manager')

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET workflow_status = 'Changes Requested',
                manager_remarks = ?, manager_remarks_at = ?,
                updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (manager_remarks, now_str, actor, now_str, target_row['id']))
    else:
        default_str = json.dumps(_build_default_presentation_board(cursor, target_row), ensure_ascii=False)
        cursor.execute('''
            INSERT INTO presentation_boards (
                emp_id, emp_no, emp_name, board_json,
                workflow_status, manager_remarks, manager_remarks_at,
                updated_by, updated_at, created_at
            ) VALUES (?, ?, ?, ?, 'Changes Requested', ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], default_str, manager_remarks, now_str, actor, now_str, now_str))

    _, _, _, batch_info = _resolve_board_trainer(cursor, target_row['id'])
    conn.commit()
    mail_result = send_presentation_board_email(
        conn,
        target_row,
        mail_type="manager_remarks_returned",
        recipient_email=str(target_row.get('email') or '').strip(),
        recipient_name=target_row.get('name') or 'Associate',
        actor_name=actor,
        batch_info=batch_info,
        remarks=manager_remarks,
    )
    conn.close()
    return jsonify({
        "success": True,
        "workflow_status": "Changes Requested",
        "manager_remarks": manager_remarks,
        "manager_remarks_at": now_str,
        "saved_at": now_str,
        "email_result": mail_result,
        "message": f"Remarks sent back to {target_row['name']}. {mail_result.get('message', '')}".strip(),
    })


@batches_kaizen_bp.route('/api/presentation_board/send_to_trainer', methods=['POST'])
def send_presentation_board_to_trainer():
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    board_payload = data.get('board')

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    is_admin = is_tps_admin_user(viewer_row.get('hierarchy_role') if viewer_row else None, viewer_no)

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    if not is_admin:
        if not viewer_row:
            conn.close()
            return jsonify({"success": False, "error": "Authentication required."}), 403
        allowed_set = {viewer_row['emp_no']} | set(get_subordinate_emp_nos(cursor, viewer_row['emp_no']))
        if target_row['emp_no'] not in allowed_set:
            conn.close()
            return jsonify({"success": False, "error": "Access Denied."}), 403

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    cur_status = (dict(existing).get('workflow_status') or 'Draft') if existing else 'Draft'
    if cur_status not in ('Manager Approved', 'Pending Trainer Review'):
        conn.close()
        return jsonify({
            "success": False,
            "error": "Manager approval is required before sending to Trainer. Please click 'Send to Manager' first."
        }), 400
    if not isinstance(board_payload, dict):
        if existing:
            try:
                board_payload = json.loads(dict(existing).get('board_json') or '{}')
            except Exception:
                board_payload = {}
        else:
            board_payload = _build_default_presentation_board(cursor, target_row)

    # Preserve trainer eval fields when submitted by non-admin
    if not is_admin and existing:
        try:
            prev_eval = json.loads(dict(existing).get('board_json') or '{}')
        except Exception:
            prev_eval = {}
        for ef in ('eval_3m', 'eval_kvp', 'eval_37', 'eval_38', 'eval_39'):
            board_payload[ef] = prev_eval.get(ef, '')

    trainer_emp_no, trainer_name, trainer_email, batch_info = _resolve_board_trainer(cursor, target_row['id'])
    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or target_row['emp_no'])
    board_str = json.dumps(board_payload, ensure_ascii=False)

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET emp_no = ?, emp_name = ?, board_json = ?,
                workflow_status = 'Pending Trainer Review',
                submitted_to_trainer_at = ?, submitted_to_trainer_by = ?,
                trainer_emp_no = ?, trainer_name = ?,
                updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (target_row['emp_no'], target_row['name'], board_str, now_str, actor, trainer_emp_no, trainer_name, actor, now_str, target_row['id']))
    else:
        cursor.execute('''
            INSERT INTO presentation_boards (
                emp_id, emp_no, emp_name, board_json,
                workflow_status, submitted_to_trainer_at, submitted_to_trainer_by,
                trainer_emp_no, trainer_name,
                updated_by, updated_at, created_at
            ) VALUES (?, ?, ?, ?, 'Pending Trainer Review', ?, ?, ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], board_str, now_str, actor, trainer_emp_no, trainer_name, actor, now_str, now_str))

    conn.commit()
    mail_result = send_presentation_board_email(
        conn,
        target_row,
        mail_type="submitted_to_trainer",
        recipient_email=trainer_email,
        recipient_name=trainer_name,
        actor_name=actor,
        batch_info=batch_info,
    )
    conn.close()
    return jsonify({
        "success": True,
        "workflow_status": "Pending Trainer Review",
        "submitted_to_trainer_at": now_str,
        "submitted_to_trainer_by": actor,
        "trainer_name": trainer_name,
        "saved_at": now_str,
        "email_result": mail_result,
        "message": f"Sent to Trainer ({trainer_name}). {mail_result.get('message', '')}".strip(),
    })


@batches_kaizen_bp.route('/api/presentation_board/trainer_submit', methods=['POST'])
def trainer_submit_presentation_board():
    data = request.get_json(silent=True) or {}
    viewer_no = str(data.get('viewer_emp_no') or request.headers.get('X-User-Emp-No') or '').strip()
    viewer_role = str(data.get('viewer_role') or request.headers.get('X-User-Role') or '').strip()
    target_emp_id = data.get('emp_id')
    target_emp_no = str(data.get('emp_no') or '').strip()
    board_payload = data.get('board')

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    viewer_row = None
    if viewer_no:
        vr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (viewer_no.upper(),)).fetchone()
        viewer_row = dict(vr) if vr else None
    effective_role = (viewer_row.get('hierarchy_role') if viewer_row else None) or viewer_role
    if not is_tps_admin_user(effective_role, viewer_no):
        conn.close()
        return jsonify({"success": False, "error": "Only a Trainer or TPS Coordinator can submit the final evaluation slide."}), 403

    tr = None
    if target_emp_id and str(target_emp_id).isdigit():
        tr = cursor.execute('SELECT * FROM employees WHERE id = ?', (int(target_emp_id),)).fetchone()
    elif target_emp_no:
        tr = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (target_emp_no.upper(),)).fetchone()
    if not tr:
        conn.close()
        return jsonify({"success": False, "error": "Target employee not found."}), 404
    target_row = dict(tr)

    existing = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (target_row['id'],)).fetchone()
    # Trainer is read-only on employee's Steps 1-5: update only the 5 evaluation fields
    if existing:
        try:
            merged_board = json.loads(dict(existing).get('board_json') or '{}')
        except Exception:
            merged_board = _build_default_presentation_board(cursor, target_row)
    else:
        merged_board = _build_default_presentation_board(cursor, target_row)
    if isinstance(board_payload, dict):
        for ef in ('eval_3m', 'eval_kvp', 'eval_37', 'eval_38', 'eval_39'):
            merged_board[ef] = board_payload.get(ef, merged_board.get(ef, ''))
    board_payload = merged_board

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    actor = f"{viewer_row['name']} (#{viewer_row['emp_no']})" if viewer_row else (viewer_no or 'TPS Trainer')
    board_str = json.dumps(board_payload, ensure_ascii=False)

    if existing:
        cursor.execute('''
            UPDATE presentation_boards
            SET emp_no = ?, emp_name = ?, board_json = ?,
                workflow_status = 'Completed',
                trainer_submitted_at = ?, trainer_submitted_by = ?,
                updated_by = ?, updated_at = ?
            WHERE emp_id = ?
        ''', (target_row['emp_no'], target_row['name'], board_str, now_str, actor, actor, now_str, target_row['id']))
    else:
        cursor.execute('''
            INSERT INTO presentation_boards (
                emp_id, emp_no, emp_name, board_json,
                workflow_status, trainer_submitted_at, trainer_submitted_by,
                updated_by, updated_at, created_at
            ) VALUES (?, ?, ?, ?, 'Completed', ?, ?, ?, ?, ?)
        ''', (target_row['id'], target_row['emp_no'], target_row['name'], board_str, now_str, actor, actor, now_str, now_str))

    _, _, _, batch_info = _resolve_board_trainer(cursor, target_row['id'])
    conn.commit()
    mail_result = send_presentation_board_email(
        conn,
        target_row,
        mail_type="trainer_completed",
        recipient_email=str(target_row.get('email') or '').strip(),
        recipient_name=target_row.get('name') or 'Associate',
        actor_name=actor,
        batch_info=batch_info,
        eval_overall=str(board_payload.get('eval_39') or '').strip(),
    )
    conn.close()
    return jsonify({
        "success": True,
        "workflow_status": "Completed",
        "trainer_submitted_at": now_str,
        "trainer_submitted_by": actor,
        "saved_at": now_str,
        "email_result": mail_result,
        "message": f"Final evaluation submitted and presentation marked Completed. {mail_result.get('message', '')}".strip(),
    })


@batches_kaizen_bp.route('/api/presentation_board/export_pptx', methods=['POST'])
def export_presentation_board_pptx():
    data = request.get_json(silent=True) or {}
    board = data.get('board')
    emp_no = str(data.get('emp_no') or 'Associate').strip()
    emp_name = str(data.get('emp_name') or '').strip()

    if not isinstance(board, dict):
        conn = get_db()
        ensure_app_schema(conn)
        cursor = conn.cursor()
        emp_id = data.get('emp_id')
        row = None
        if emp_id and str(emp_id).isdigit():
            row = cursor.execute('SELECT * FROM presentation_boards WHERE emp_id = ?', (int(emp_id),)).fetchone()
        elif emp_no:
            row = cursor.execute('SELECT * FROM presentation_boards WHERE UPPER(emp_no) = ?', (emp_no.upper(),)).fetchone()
        if row:
            rd = dict(row)
            emp_name = emp_name or rd.get('emp_name') or ''
            emp_no = rd.get('emp_no') or emp_no
            try:
                board = json.loads(rd.get('board_json') or '{}')
            except Exception:
                board = {}
        conn.close()

    if not isinstance(board, dict):
        return jsonify({"success": False, "error": "Presentation board data missing."}), 400

    pptx_bytes = build_presentation_pptx_bytes(board, emp_name=emp_name, emp_no=emp_no)
    safe_no = "".join(ch for ch in emp_no if ch.isalnum() or ch in ('-', '_')) or 'Board'
    return Response(
        pptx_bytes,
        mimetype='application/vnd.openxmlformats-officedocument.presentationml.presentation',
        headers={'Content-Disposition': f'attachment; filename="TPS_Presentation_Board_{safe_no}.pptx"'}
    )

# ==========================================
# DEPARTMENT TPS NOMINATIONS / PROPOSALS (API-FED VIEW)
# ==========================================
