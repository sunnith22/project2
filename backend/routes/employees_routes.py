import os
import re
import json
import time
import math
import random
from datetime import datetime, timedelta
from flask import Blueprint, current_app, render_template, jsonify, request
import config
from init_db import upgrade_and_seed_hierarchy, ensure_app_schema
from emp_sync import (
    sync_employees_data,
    fetch_and_sync_from_api,
    resolve_unknown_employee_from_api,
    ensure_sync_columns,
    trigger_debounced_emp_sync
)
from kaizen_sync import (
    sync_kaizens_data,
    fetch_and_sync_kaizens_from_api,
    APPROVED_KAIZEN_STATUSES
)
from core import (
    BASE_DIR, FRONTEND_DIR, STATIC_DIR, UPLOAD_FOLDER, UPLOAD_AVATAR_FOLDER, get_db,
    TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
    ADMIN_ROLES, ADMIN_EMP_NOS, is_tps_admin_user,
    is_emp_basic_certified, is_emp_advance_certified,
    TPS_JOURNEY_STAGES, TPS_BASIC_STAGE_MAX, TPS_TOTAL_STAGES,
    get_tps_stage_label, compute_effective_tps_stage, sync_completed_training_stages,
    compute_basic_stage_deadlines,
    PLANT_MAP_ZONES, map_working_area_to_zone,
    DEPT_GROUPS, map_working_area_to_dept_group,
    get_subordinate_emp_nos, KVP_MASTER, HIERARCHY_CONFIG
)

employees_bp = Blueprint('employees_bp', __name__)

@employees_bp.route('/api/employees')
def get_employees():
    trigger_debounced_emp_sync(get_db)
    supervisor = request.args.get('supervisor') or request.args.get('current_user')
    include_self = request.args.get('include_self', 'true').lower() == 'true'
    area = request.args.get('area')
    search = request.args.get('search')
    level = request.args.get('level')
    role = request.args.get('role')
    category = request.args.get('category')
    eligible_only = request.args.get('eligible_only', 'false').lower() == 'true'

    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
    cursor = conn.cursor()

    allowed_emp_nos = None
    if supervisor:
        sup_clean = str(supervisor).strip()
        user_row = cursor.execute(
            "SELECT emp_no, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?",
            (sup_clean.upper(),)
        ).fetchone()
        u_role = (user_row['hierarchy_role'] if isinstance(user_row, dict) else user_row[1]) if user_row else None
        if not is_tps_admin_user(u_role, sup_clean):
            sub_nos = get_subordinate_emp_nos(cursor, user_row['emp_no'] if user_row else sup_clean)
            if include_self and (user_row['emp_no'] if user_row else sup_clean) not in sub_nos:
                sub_nos.insert(0, user_row['emp_no'] if user_row else sup_clean)
            allowed_emp_nos = sub_nos

    query = 'SELECT * FROM employees WHERE 1=1'
    params = []

    if allowed_emp_nos is not None:
        if not allowed_emp_nos:
            conn.close()
            return jsonify([])
        placeholders = ','.join(['?'] * len(allowed_emp_nos))
        query += f' AND emp_no IN ({placeholders})'
        params.extend(allowed_emp_nos)

    if area and area != 'ALL':
        area_list = [x.strip().upper() for x in str(area).split(',') if x.strip() and x.strip().upper() != 'ALL']
        if area_list:
            aph = ','.join(['?'] * len(area_list))
            query += f' AND UPPER(COALESCE(working_area, \'\')) IN ({aph})'
            params.extend(area_list)
    if level and level != 'ALL':
        query += ' AND current_level = ?'
        params.append(int(level))
    if role and role != 'ALL':
        query += ' AND hierarchy_role = ?'
        params.append(role)
    if category == 'TPS Basics':
        query += " AND hierarchy_role IN ('AE', 'TL')"
    elif category == 'TPS Advance':
        query += " AND hierarchy_role IN ('GL', 'AM', 'DM')"
    elif eligible_only:
        query += " AND hierarchy_role IN ('AE', 'TL', 'GL', 'AM', 'DM')"
    if search:
        query += ' AND (UPPER(name) LIKE ? OR UPPER(emp_no) LIKE ? OR UPPER(boss_name) LIKE ? OR UPPER(working_area) LIKE ?)'
        sq = f'%{search.upper()}%'
        params.extend([sq, sq, sq, sq])

    query += ' ORDER BY hierarchy_rank ASC, name ASC'
    rows = cursor.execute(query, params).fetchall()
    emps = [dict(r) for r in rows]

    # Attach live Kaizen totals & Avg Kaizen Points (Total points / No. of Approved Kaizens)
    kzn_rows = cursor.execute(
        "SELECT emp_id, UPPER(COALESCE(emp_no, '')) AS emp_no, UPPER(COALESCE(status, '')) AS status, COALESCE(points, 0) AS points FROM kaizen_requests"
    ).fetchall()
    kzn_by_eid = {}
    kzn_by_eno = {}
    for kr in kzn_rows:
        kd = dict(kr)
        eid_k = kd.get('emp_id')
        eno_k = (kd.get('emp_no') or '').strip().upper()
        pts = int(kd.get('points') or 0)
        is_app = kd.get('status') in APPROVED_KAIZEN_STATUSES
        if eid_k:
            cur = kzn_by_eid.setdefault(eid_k, [0, 0, 0])
            cur[0] += 1
            if is_app:
                cur[1] += 1
            cur[2] += pts
        if eno_k:
            for v in ({eno_k, eno_k.lstrip('0') or '0', eno_k.zfill(5)} if eno_k.isdigit() else {eno_k}):
                cur = kzn_by_eno.setdefault(v, [0, 0, 0])
                cur[0] += 1
                if is_app:
                    cur[1] += 1
                cur[2] += pts

    # Batch enrollment stage fallback map (Stages 1-17)
    enroll_stage_by_eno = {}
    basic_done_enos = set()
    adv_done_enos = set()
    be_rows_by_eid = {}
    be_rows_by_eno = {}
    try:
        be_rows = cursor.execute("""
            SELECT be.id AS be_id, be.emp_id, UPPER(COALESCE(be.emp_no, '')) AS emp_no,
                   COALESCE(be.category, tb.category, '') AS cat,
                   COALESCE(be.completion_status, '') AS completion_status,
                   tb.start_date, tb.end_date, COALESCE(tb.status, '') AS batch_status
            FROM batch_enrollments be
            LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)
            WHERE LOWER(COALESCE(be.completion_status, '')) NOT IN ('dropped', 'cancelled')
        """).fetchall()
        today_s = datetime.now().strftime('%Y-%m-%d')
        for br in be_rows:
            bd = dict(br)
            eid_b = bd.get('emp_id')
            eno_b = (bd.get('emp_no') or '').strip().upper()
            st_txt = str(bd.get('completion_status') or '').strip()
            st_l = st_txt.lower()
            bst_l = str(bd.get('batch_status') or '').strip().lower()
            end_s = str(bd.get('end_date') or bd.get('start_date') or '').strip()[:10]
            cat_b = str(bd.get('cat') or '').strip()
            is_batch_done = (
                bst_l == 'completed'
                or st_l in ('training completed', 'certified', 'completed')
                or (len(end_s) == 10 and end_s < today_s)
            )
            if eid_b is not None:
                be_rows_by_eid.setdefault(int(eid_b), []).append(bd)
            if eno_b:
                be_rows_by_eno.setdefault(eno_b, []).append(bd)
                if is_batch_done:
                    if 'advance' in cat_b.lower():
                        adv_done_enos.add(eno_b)
                    else:
                        basic_done_enos.add(eno_b)
                if eno_b.isdigit():
                    u_no = eno_b.lstrip('0') or '0'
                    p_no = eno_b.zfill(5)
                    be_rows_by_eno.setdefault(u_no, []).append(bd)
                    be_rows_by_eno.setdefault(p_no, []).append(bd)
                    if is_batch_done:
                        if 'advance' in cat_b.lower():
                            adv_done_enos.update((u_no, p_no))
                        else:
                            basic_done_enos.update((u_no, p_no))
                stg = 0
                m_stg = re.search(r'stage\s*(\d+)', st_txt, re.IGNORECASE)
                if m_stg:
                    stg = max(1, min(TPS_TOTAL_STAGES, int(m_stg.group(1))))
                elif st_l in ('certified', 'completed'):
                    stg = TPS_TOTAL_STAGES if cat_b == 'TPS Advance' else TPS_BASIC_STAGE_MAX
                elif 'training completed' in st_l:
                    stg = 1
                if stg > enroll_stage_by_eno.get(eno_b, 0):
                    enroll_stage_by_eno[eno_b] = stg
    except Exception:
        pass

    # Stage proof PDF map by emp_id
    proofs_by_emp = {}
    proofs_by_emp_stage = {}
    try:
        ev_rows = cursor.execute(
            'SELECT id, emp_id, step_num, step_title, filename, file_url, file_size, uploaded_at, remarks FROM step_evidence ORDER BY id DESC'
        ).fetchall()
        for evr in ev_rows:
            evd = dict(evr)
            eid_p = evd.get('emp_id')
            if eid_p is not None:
                proofs_by_emp.setdefault(eid_p, []).append(evd)
                proofs_by_emp_stage.setdefault(eid_p, {}).setdefault(int(evd.get('step_num') or 0), []).append(evd)
    except Exception:
        pass

    # Latest certification issue date per employee for Stage 8 submission check
    cert_date_by_emp = {}
    try:
        cert_rows = cursor.execute('SELECT emp_id, issue_date FROM certifications ORDER BY id DESC').fetchall()
        for cr in cert_rows:
            cd = dict(cr)
            eid_c = cd.get('emp_id')
            if eid_c is not None and eid_c not in cert_date_by_emp and cd.get('issue_date'):
                cert_date_by_emp[eid_c] = cd.get('issue_date')
    except Exception:
        pass

    today_dt = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    for e in emps:
        eno = str(e.get('emp_no') or '').strip().upper()
        agg = kzn_by_eid.get(e['id']) or kzn_by_eno.get(eno) or (kzn_by_eno.get(eno.zfill(5)) if eno.isdigit() else None)
        if agg:
            sub_c, app_c, tot_pts = agg
            e['kaizens_submitted'] = sub_c
            e['kaizens_approved'] = app_c
            e['total_kaizen_points'] = tot_pts
            e['avg_kaizen_points'] = round(tot_pts / app_c, 1) if app_c > 0 else 0.0
        else:
            app_c = int(e.get('kaizens_approved') or 0)
            e['total_kaizen_points'] = 0
            e['avg_kaizen_points'] = 0.0

        # Gather unique batch enrollment rows for this employee
        emp_be_raw = list(be_rows_by_eid.get(int(e['id']), []))
        for eno_key in ({eno, eno.lstrip('0') or '0', eno.zfill(5)} if eno.isdigit() else {eno}):
            if eno_key:
                emp_be_raw.extend(be_rows_by_eno.get(eno_key, []))
        seen_be = set()
        emp_be_rows = []
        for br in emp_be_raw:
            bid_k = br.get('be_id')
            if bid_k in seen_be:
                continue
            seen_be.add(bid_k)
            emp_be_rows.append(br)

        eff_stage = compute_effective_tps_stage(e, enroll_stage=enroll_stage_by_eno.get(eno, 0))
        dl_info = compute_basic_stage_deadlines(
            e, eff_stage, emp_be_rows, proofs_by_emp_stage.get(e['id'], {}),
            cert_issue_date=cert_date_by_emp.get(e['id']), today_dt=today_dt
        )
        e['tps_stage'] = eff_stage
        e['tps_stage_label'] = get_tps_stage_label(eff_stage)
        e['stage_proofs'] = proofs_by_emp.get(e['id'], [])
        e['progress_status'] = dl_info['progress_status']
        e['progress_status_reason'] = dl_info['progress_status_reason']
        e['basic_training_completed'] = bool(is_emp_basic_certified(e) or eno in basic_done_enos or (e.get('hierarchy_role') in TPS_BASIC_ROLES and int(e.get('training_status') or 0) >= 2))
        e['advance_training_completed'] = bool(is_emp_advance_certified(e) or eno in adv_done_enos or (e.get('hierarchy_role') in TPS_ADVANCE_ROLES and int(e.get('training_status') or 0) >= 2))
        e.pop('password', None)

    conn.close()
    return jsonify(emps)

@employees_bp.route('/api/employees/<int:emp_id>')
def get_employee(emp_id):
    conn = get_db()
    cursor = conn.cursor()
    emp = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Not found"}), 404

    emp_dict = dict(emp)

    challenges = cursor.execute('SELECT * FROM komarigoto WHERE emp_id = ?', (emp_id,)).fetchall()
    certs = cursor.execute('SELECT * FROM certifications WHERE emp_id = ?', (emp_id,)).fetchall()
    kaizens = cursor.execute('SELECT * FROM kaizen_requests WHERE emp_id = ?', (emp_id,)).fetchall()

    # Query step evidence if table exists
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS step_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            emp_id INTEGER,
            step_num INTEGER,
            step_title TEXT,
            filename TEXT,
            file_url TEXT,
            file_size TEXT,
            uploaded_at TEXT,
            remarks TEXT,
            FOREIGN KEY (emp_id) REFERENCES employees (id)
        )
    ''')
    conn.commit()
    evidence_rows = cursor.execute('SELECT * FROM step_evidence WHERE emp_id = ? ORDER BY step_num ASC, id DESC', (emp_id,)).fetchall()

    # Subordinates count
    sub_nos = get_subordinate_emp_nos(cursor, emp_dict['emp_no'])
    emp_dict['subordinates_count'] = len(sub_nos)
    emp_dict['subordinate_emp_nos'] = sub_nos

    emp_dict['challenges'] = [dict(c) for c in challenges]
    emp_dict['certifications'] = [dict(c) for c in certs]
    emp_dict['kaizen_history'] = [dict(k) for k in kaizens]
    emp_dict['evidence'] = [dict(ev) for ev in evidence_rows]
    emp_dict.pop('password', None)
    conn.close()
    return jsonify(emp_dict)

@employees_bp.route('/api/employees/<int:emp_id>/journey_update', methods=['POST'])
def update_journey(emp_id):
    data = request.get_json(silent=True) or {}
    field = data.get('field')
    val = data.get('value')

    allowed_fields = [
        'training_status', 'pre_test_score', 'post_test_score', 'assignment_status',
        'presentation_mgr', 'presentation_vp', 'presentation_dmd',
        'practitioner_certified', 'jishuken_1', 'jishuken_2',
        'champion_eval', 'champion_certified', 'current_level', 'target_level',
        'tps_stage'
    ]
    if field not in allowed_fields:
        return jsonify({"error": "Invalid field"}), 400

    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
    cursor = conn.cursor()
    if field == 'tps_stage':
        try:
            stage_val = max(0, min(TPS_TOTAL_STAGES, int(val)))
        except (TypeError, ValueError):
            conn.close()
            return jsonify({"error": f"tps_stage must be an integer between 0 and {TPS_TOTAL_STAGES}"}), 400
        trn_val = 2 if stage_val >= 1 else 0
        cursor.execute('UPDATE employees SET tps_stage = ?, training_status = ? WHERE id = ?', (stage_val, trn_val, emp_id))
    else:
        cursor.execute(f'UPDATE employees SET {field} = ? WHERE id = ?', (val, emp_id))

    # Auto logic check: If presentation_mgr and presentation_vp are completed, award practitioner cert
    emp = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if  emp and emp['presentation_mgr'] == 2 and emp['presentation_vp'] == 2 and emp['practitioner_certified'] == 0:
        cursor.execute('UPDATE employees SET practitioner_certified = 1, current_level = 2, target_level = 3 WHERE id = ?', (emp_id,))
        cert_no = f"TIEI/TPS/2026/{str(emp_id).zfill(3)}"
        cursor.execute('''
            INSERT OR IGNORE INTO certifications (cert_no, emp_id, emp_name, level_name, issue_date, signatory, status)
            VALUES (?, ?, ?, 'Level 2 - TPS Practitioner', date('now'), 'Antony John Sudhakar P (VP)', 'Active')
        ''', (cert_no, emp_id, emp['name'] if emp else 'Unknown'))

    conn.commit()
    updated_emp = cursor.execute(
        'SELECT * FROM employees WHERE id = ?',
        (emp_id,)
    ).fetchone()
    conn.close()
    if not updated_emp:
        return jsonify({"error": "Employee not found"}), 404
    return jsonify(dict(updated_emp))


@employees_bp.route('/api/employees/<int:emp_id>/stage_update', methods=['POST'])
def update_employee_stage_with_proof(emp_id):
    """
    Manual Skill Matrix stage update restricted to Trainer & TPS Coordinator ONLY,
    requiring a mandatory .pdf proof upload stored in step_evidence.
    """
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    auth_role = request.headers.get('X-User-Role') or request.form.get('user_role')
    auth_emp_no = request.headers.get('X-User-Emp-No') or request.form.get('user_emp_no')
    admin_name = 'TPS Coordinator'
    if auth_emp_no:
        ar = cursor.execute(
            'SELECT name, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?',
            (str(auth_emp_no).strip().upper(),)
        ).fetchone()
        if ar:
            admin_name = ar['name'] if isinstance(ar, dict) else ar[0]
            auth_role = ar['hierarchy_role'] if isinstance(ar, dict) else ar[1]

    if not is_tps_admin_user(auth_role, auth_emp_no):
        conn.close()
        return jsonify({"success": False, "error": "Access Denied: Only TPS Trainer or TPS Coordinator can manually update stages."}), 403

    emp_row = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if not emp_row:
        conn.close()
        return jsonify({"success": False, "error": "Employee not found"}), 404
    emp_d = dict(emp_row)

    try:
        stage_val = int(request.form.get('tps_stage'))
        if stage_val < 0 or stage_val > TPS_TOTAL_STAGES:
            raise ValueError()
    except (TypeError, ValueError):
        conn.close()
        return jsonify({"success": False, "error": f"tps_stage must be an integer between 0 and {TPS_TOTAL_STAGES}."}), 400

    file = request.files.get('file')
    if not file or not file.filename:
        conn.close()
        return jsonify({"success": False, "error": "Mandatory PDF upload is required to update employee stage."}), 400

    orig_filename = os.path.basename(file.filename).strip()
    if not orig_filename.lower().endswith('.pdf'):
        conn.close()
        return jsonify({"success": False, "error": "Only .pdf files are allowed for stage verification proof."}), 400

    file_bytes = file.read()
    if not file_bytes or not file_bytes[:8].lstrip().startswith(b'%PDF'):
        conn.close()
        return jsonify({"success": False, "error": "Uploaded file must be a valid non-empty PDF document."}), 400

    safe_base = re.sub(r'[^A-Za-z0-9._-]+', '_', orig_filename)
    ts_tag = datetime.now().strftime('%Y%m%d_%H%M%S')
    stored_filename = f"emp{emp_id}_stage{stage_val}_{ts_tag}_{safe_base}"
    save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], stored_filename)
    with open(save_path, 'wb') as out_f:
        out_f.write(file_bytes)

    file_url = f'/static/uploads/{stored_filename}'
    file_size = f"{round(len(file_bytes) / 1024, 1)} KB"
    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    stage_title = get_tps_stage_label(stage_val)
    remarks_raw = str(request.form.get('remarks') or '').strip()
    remarks_full = f"{remarks_raw} (Updated by {admin_name})".strip() if remarks_raw else f"Updated by {admin_name}"

    cursor.execute('''
        INSERT INTO step_evidence (emp_id, step_num, step_title, filename, file_url, file_size, uploaded_at, remarks)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    ''', (emp_id, stage_val, stage_title, orig_filename, file_url, file_size, now_iso, remarks_full))

    trn_val = 2 if stage_val >= 1 else 0
    role = emp_d.get('hierarchy_role')
    is_adv_role = role in TPS_ADVANCE_ROLES

    if stage_val >= TPS_TOTAL_STAGES:
        cursor.execute(
            '''UPDATE employees
               SET tps_stage = ?, training_status = 2,
                   tps_advance_certified = 1, champion_certified = 1,
                   current_level = 3, target_level = 4
               WHERE id = ?''',
            (TPS_TOTAL_STAGES, emp_id)
        )
    elif stage_val >= TPS_BASIC_STAGE_MAX:
        if is_adv_role:
            cursor.execute(
                '''UPDATE employees
                   SET tps_stage = ?, training_status = 2,
                       practitioner_certified = 1,
                       tps_advance_certified = 0, champion_certified = 0,
                       current_level = 2, target_level = 3
                   WHERE id = ?''',
                (stage_val, emp_id)
            )
        else:
            cursor.execute(
                '''UPDATE employees
                   SET tps_stage = ?, training_status = 2,
                       tps_basic_certified = 1, practitioner_certified = 1,
                       current_level = 2, target_level = 3
                   WHERE id = ?''',
                (stage_val, emp_id)
            )
    else:
        cursor.execute(
            '''UPDATE employees
               SET tps_stage = ?, training_status = ?,
                   tps_basic_certified = 0, practitioner_certified = 0,
                   tps_advance_certified = 0, champion_certified = 0,
                   current_level = 1
               WHERE id = ?''',
            (stage_val, trn_val, emp_id)
        )

    conn.commit()
    updated_emp = dict(cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone())
    proofs = [
        dict(r) for r in cursor.execute(
            'SELECT id, emp_id, step_num, step_title, filename, file_url, file_size, uploaded_at, remarks FROM step_evidence WHERE emp_id = ? ORDER BY id DESC',
            (emp_id,)
        ).fetchall()
    ]
    conn.close()

    updated_emp['tps_stage'] = compute_effective_tps_stage(updated_emp)
    updated_emp['tps_stage_label'] = get_tps_stage_label(updated_emp['tps_stage'])
    updated_emp['stage_proofs'] = proofs

    return jsonify({
        "success": True,
        "employee": updated_emp,
        "evidence": {
            "step_num": stage_val,
            "step_title": stage_title,
            "filename": orig_filename,
            "file_url": file_url,
            "file_size": file_size,
            "uploaded_at": now_iso,
            "remarks": remarks_full
        },
        "message": f"Updated {updated_emp['name']} to {stage_title} with PDF proof ({orig_filename})."
    })

@employees_bp.route('/api/profile/avatar', methods=['POST', 'DELETE'])
@employees_bp.route('/api/employees/<emp_identifier>/avatar', methods=['POST', 'DELETE'])
def manage_employee_avatar(emp_identifier=None):
    """
    Uploads or removes an employee's personal profile picture.
    Stores files securely in: frontend/static/uploads/avatars/
    Updates the 'avatar' column in the employees database table.
    """
    conn = get_db()
    cursor = conn.cursor()

    emp_no_arg = request.form.get('emp_no') or request.args.get('emp_no')
    emp_id_arg = request.form.get('emp_id') or request.args.get('emp_id')
    identifier = emp_identifier or emp_no_arg or emp_id_arg

    if not identifier and request.is_json:
        data = request.get_json(silent=True) or {}
        identifier = data.get('emp_no') or data.get('emp_id')

    if not identifier:
        conn.close()
        return jsonify({"success": False, "error": "Employee identifier (emp_no or emp_id) is required"}), 400

    emp = None
    if str(identifier).isdigit():
        emp = cursor.execute('SELECT * FROM employees WHERE id = ? OR emp_no = ?', (int(identifier), str(identifier))).fetchone()
    if not emp:
        emp = cursor.execute('SELECT * FROM employees WHERE emp_no = ?', (str(identifier),)).fetchone()

    if not emp:
        conn.close()
        return jsonify({"success": False, "error": f"Employee '{identifier}' not found in master records"}), 404

    emp_id = emp['id']
    emp_no = emp['emp_no']

    if request.method == 'DELETE':
        old_avatar = emp.get('avatar') if isinstance(emp, dict) else emp['avatar']
        if old_avatar and str(old_avatar).startswith('/static/uploads/avatars/'):
            old_file_path = os.path.join(FRONTEND_DIR, str(old_avatar).lstrip('/'))
            if os.path.exists(old_file_path):
                try:
                    os.remove(old_file_path)
                except Exception as e:
                    print(f"[AVATAR DELETE] Note: Could not remove old file {old_file_path}: {e}")

        cursor.execute('UPDATE employees SET avatar = NULL WHERE id = ?', (emp_id,))
        conn.commit()
        conn.close()
        return jsonify({
            "success": True,
            "message": "Profile photo removed successfully",
            "avatar_url": None,
            "emp_no": emp_no
        })

    # POST method: Save uploaded photo
    if 'file' not in request.files:
        conn.close()
        return jsonify({"success": False, "error": "No file uploaded. Expected 'file' parameter."}), 400

    file = request.files['file']
    if not file or not file.filename:
        conn.close()
        return jsonify({"success": False, "error": "No file selected."}), 400

    allowed_exts = {'png', 'jpg', 'jpeg', 'webp', 'gif'}
    ext = file.filename.rsplit('.', 1)[-1].lower() if '.' in file.filename else ''
    if ext not in allowed_exts:
        conn.close()
        return jsonify({"success": False, "error": f"Invalid image format '.{ext}'. Allowed: {', '.join(allowed_exts)}"}), 400

    # Clean up previous local avatar file if it exists
    old_avatar = emp.get('avatar') if isinstance(emp, dict) else emp['avatar']
    if old_avatar and str(old_avatar).startswith('/static/uploads/avatars/'):
        old_file_path = os.path.join(FRONTEND_DIR, str(old_avatar).lstrip('/'))
        if os.path.exists(old_file_path):
            try:
                os.remove(old_file_path)
            except Exception as e:
                print(f"[AVATAR UPDATE] Note: Could not remove previous file {old_file_path}: {e}")

    timestamp = int(time.time())
    new_filename = f"avatar_emp{emp_no}_{timestamp}.{ext}"
    avatar_dir = os.path.join(STATIC_DIR, 'uploads', 'avatars')
    os.makedirs(avatar_dir, exist_ok=True)
    save_path = os.path.join(avatar_dir, new_filename)

    file.save(save_path)
    file_url = f"/static/uploads/avatars/{new_filename}"

    cursor.execute('UPDATE employees SET avatar = ? WHERE id = ?', (file_url, emp_id))
    conn.commit()
    conn.close()

    return jsonify({
        "success": True,
        "avatar_url": file_url,
        "emp_no": emp_no,
        "filename": new_filename,
        "storage_path": save_path,
        "message": f"Profile photo updated successfully for employee #{emp_no}"
    })

@employees_bp.route('/api/employees/<int:emp_id>/evidence', methods=['GET', 'POST'])
def manage_step_evidence(emp_id):
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS step_evidence (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            emp_id INTEGER,
            step_num INTEGER,
            step_title TEXT,
            filename TEXT,
            file_url TEXT,
            file_size TEXT,
            uploaded_at TEXT,
            remarks TEXT,
            FOREIGN KEY (emp_id) REFERENCES employees (id)
        )
    ''')
    conn.commit()

    if request.method == 'POST':
        if request.is_json:
            data = request.get_json(silent=True) or {}
            step_num = int(data.get('step_num', 1))
            step_title = data.get('step_title', '')
            filename = data.get('filename', f'Evidence_Step_{step_num}.pdf')
            file_url = data.get('file_url', f'/static/uploads/{filename}')
            file_size = data.get('file_size', '124 KB')
            remarks = data.get('remarks', '')
        else:
            step_num = int(request.form.get('step_num', 1))
            step_title = request.form.get('step_title', '')
            remarks = request.form.get('remarks', '')
            file = request.files.get('file')
            if file and file.filename:
                clean_name = os.path.basename(file.filename).replace(' ', '_')
                stored_filename = f"emp{emp_id}_step{step_num}_{clean_name}"
                save_path = os.path.join(current_app.config['UPLOAD_FOLDER'], stored_filename)
                file.save(save_path)
                filename = file.filename
                file_url = f'/static/uploads/{stored_filename}'
                file_size = f"{round(os.path.getsize(save_path) / 1024, 1)} KB"
            else:
                filename = request.form.get('filename', f'Evidence_Step_{step_num}.pdf')
                file_url = f'/static/uploads/{filename}'
                file_size = request.form.get('file_size', '142 KB')

        cursor.execute('''
            INSERT INTO step_evidence (emp_id, step_num, step_title, filename, file_url, file_size, uploaded_at, remarks)
            VALUES (?, ?, ?, ?, ?, ?, datetime('now'), ?)
        ''', (emp_id, step_num, step_title, filename, file_url, file_size, remarks))
        conn.commit()

        row = cursor.execute('SELECT * FROM step_evidence WHERE id = last_insert_rowid()').fetchone()
        conn.close()
        if not row:
            return jsonify({"error": "Evidence record not found"}), 404

        return jsonify(dict(row))

    rows = cursor.execute('SELECT * FROM step_evidence WHERE emp_id = ? ORDER BY step_num ASC, id DESC', (emp_id,)).fetchall()
    evidence_list = [dict(r) for r in rows]
    conn.close()
    return jsonify(evidence_list)


@employees_bp.route('/api/certifications')
def get_certifications():
    supervisor = request.args.get('supervisor') or request.args.get('emp_no')
    conn = get_db()
    cursor = conn.cursor()

    where_sql = ""
    params = []
    if supervisor:
        sup_clean = str(supervisor).strip()
        user_row = cursor.execute(
            "SELECT emp_no, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?",
            (sup_clean.upper(),)
        ).fetchone()
        u_role = (user_row['hierarchy_role'] if isinstance(user_row, dict) else user_row[1]) if user_row else None
        if not is_tps_admin_user(u_role, sup_clean):
            u_emp = user_row['emp_no'] if user_row else sup_clean
            allowed = [u_emp] + get_subordinate_emp_nos(cursor, u_emp)
            placeholders = ','.join(['?'] * len(allowed))
            where_sql = f" WHERE e.emp_no IN ({placeholders})"
            params = allowed

    rows = cursor.execute(f'''
        SELECT c.*, e.division, e.working_area, e.designation, e.emp_no, e.hierarchy_role,
               COALESCE(e.tps_basic_certified, 0) as tps_basic_certified,
               COALESCE(e.tps_advance_certified, 0) as tps_advance_certified
        FROM certifications c 
        JOIN employees e ON c.emp_id = e.id 
        {where_sql}
        ORDER BY c.id DESC
    ''', params).fetchall()
    certs = [dict(r) for r in rows]
    conn.close()
    return jsonify(certs)

@employees_bp.route('/api/certifications/issue', methods=['POST'])
def issue_certification():
    data = request.get_json(silent=True) or {}
    emp_id = data.get('emp_id')
    category = data.get('category')
    level_name = data.get('level_name')
    signatory = data.get('signatory', 'TPS Coordinator (TIEI)')
    batch_code = data.get('batch_code')

    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
    cursor = conn.cursor()
    emp = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Employee not found"}), 404

    emp_d = dict(emp)
    role = emp_d.get('hierarchy_role')
    if not category:
        category = 'TPS Advance' if (role in TPS_ADVANCE_ROLES or (level_name and ('Advance' in level_name or 'Level 3' in level_name))) else 'TPS Basics'
    if not level_name:
        level_name = 'TPS Advance (GL / AM / DM)' if category == 'TPS Advance' else 'TPS Basics (AE / TL)'

    cert_no = f"TIEI/TPS/2026/{emp_d['emp_no']}-{random.randint(100,999)}"
    today_str = datetime.now().strftime('%Y-%m-%d')
    cursor.execute('''
        INSERT INTO certifications (cert_no, emp_id, emp_name, level_name, issue_date, signatory, status, batch_code)
        VALUES (?, ?, ?, ?, ?, ?, 'Active', ?)
    ''', (cert_no, emp_id, emp_d['name'], level_name, today_str, signatory, batch_code))

    if category == 'TPS Advance':
        cursor.execute(
            'UPDATE employees SET tps_advance_certified = 1, champion_certified = 1, current_level = 3, target_level = 4, training_status = 2, tps_stage = 15 WHERE id = ?',
            (emp_id,)
        )
    else:
        cursor.execute(
            'UPDATE employees SET tps_basic_certified = 1, practitioner_certified = 1, current_level = 2, target_level = 3, training_status = 2, tps_stage = 8 WHERE id = ?',
            (emp_id,)
        )

    conn.commit()
    conn.close()
    return jsonify({"success": True, "cert_no": cert_no, "category": category})

