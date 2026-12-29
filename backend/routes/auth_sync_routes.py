import os
import hmac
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
    ensure_sync_columns
)
from kaizen_sync import (
    sync_kaizens_data,
    fetch_and_sync_kaizens_from_api,
    APPROVED_KAIZEN_STATUSES
)
from core import (
    BASE_DIR, UPLOAD_FOLDER, UPLOAD_AVATAR_FOLDER, get_db,
    TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
    ADMIN_ROLES, ADMIN_EMP_NOS, is_tps_admin_user,
    is_emp_basic_certified, is_emp_advance_certified,
    PLANT_MAP_ZONES, map_working_area_to_zone,
    DEPT_GROUPS, map_working_area_to_dept_group,
    get_subordinate_emp_nos, KVP_MASTER, HIERARCHY_CONFIG
)

auth_bp = Blueprint('auth_bp', __name__)

@auth_bp.route('/')
def index():
    return render_template('index.html')

@auth_bp.route('/api/viewpoints_21')
def get_viewpoints():
    return jsonify(KVP_MASTER)

@auth_bp.route('/api/hierarchy_roles')
def get_hierarchy_roles():
    return jsonify(HIERARCHY_CONFIG)

# Authentication & Hierarchy Sign-In
@auth_bp.route('/api/login', methods=['POST'])
def api_login():
    data = request.get_json(silent=True) or {}
    raw_input = str(data.get('emp_no', '')).strip()
    password = str(data.get('password', '')).strip()

    if not raw_input:
        return jsonify({"success": False, "error": "Please enter an Employee ID or Email"}), 400

    clean_id = raw_input.lstrip('#').strip()
    upper_id = clean_id.upper()
    lower_email = raw_input.lower().strip()

    conn = get_db()
    ensure_sync_columns(conn)
    cursor = conn.cursor()

    # Search strategy in strict order of priority:
    # 1. Exact match by emp_no
    emp = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (upper_id,)).fetchone()

    # 2. Match by email
    if not emp and '@' in lower_email:
        emp = cursor.execute('SELECT * FROM employees WHERE LOWER(email) = ?', (lower_email,)).fetchone()

    # 3. Match with zero-padding (e.g. '9069' -> '09069') or zero-stripped ('09069' -> '9069')
    if not emp and clean_id.isdigit():
        padded = clean_id.zfill(5).upper()
        stripped = clean_id.lstrip('0').upper()
        emp = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ? OR UPPER(emp_no) = ?', (padded, stripped)).fetchone()

    # 4. Match prefix before @ against emp_no
    if not emp and '@' in raw_input:
        prefix = raw_input.split('@')[0].strip().upper()
        emp = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (prefix,)).fetchone()

    if not emp:
        # Dynamic fallback: if associate is not found locally, auto-query external API from backend in real-time
        fresh_emp = resolve_unknown_employee_from_api(conn, raw_input)
        if fresh_emp:
            emp = fresh_emp

    if not emp:
        conn.close()
        return jsonify({"success": False, "error": f"Employee ID or account '{raw_input}' not found in TIEI plant records"}), 404

    emp_dict = dict(emp)
    stored_password = str(emp_dict.get('password') or 'tiei123').strip()
    if not password or not hmac.compare_digest(password.encode('utf-8'), stored_password.encode('utf-8')):
        conn.close()
        return jsonify({"success": False, "error": "Invalid password. Please check your password and try again."}), 401
    emp_dict.pop('password', None)

    # Check if enrolled in any training batch or authorized to view attendance
    is_enrolled = False
    if is_tps_admin_user(emp_dict.get('hierarchy_role'), emp_dict.get('emp_no')):
        is_enrolled = True
    elif (emp_dict.get('training_status') or 0) >= 1:
        is_enrolled = True
    else:
        enroll_row = cursor.execute('SELECT COUNT(*) FROM batch_enrollments WHERE emp_id = ? OR UPPER(emp_no) = ?', (emp_dict['id'], str(emp_dict['emp_no']).upper())).fetchone()
        enroll_cnt = (enroll_row[0] if not isinstance(enroll_row, dict) else list(enroll_row.values())[0]) if enroll_row else 0
        if enroll_cnt > 0:
            is_enrolled = True
        else:
            att_row = cursor.execute('SELECT COUNT(*) FROM training_attendance WHERE emp_id = ? OR UPPER(emp_no) = ?', (emp_dict['id'], str(emp_dict['emp_no']).upper())).fetchone()
            att_cnt = (att_row[0] if not isinstance(att_row, dict) else list(att_row.values())[0]) if att_row else 0
            if att_cnt > 0:
                is_enrolled = True
            else:
                nom_row = cursor.execute("SELECT COUNT(*) FROM department_nominations WHERE UPPER(emp_no) = ? AND status IN ('Enrolled in Batch', 'Training Completed', 'Enrolled', 'Completed', 'Approved')", (str(emp_dict['emp_no']).upper(),)).fetchone()
                nom_cnt = (nom_row[0] if not isinstance(nom_row, dict) else list(nom_row.values())[0]) if nom_row else 0
                if nom_cnt > 0:
                    is_enrolled = True

    emp_dict['is_enrolled'] = is_enrolled
    emp_dict['is_enrolled_in_batch'] = is_enrolled

    # Fetch recursive subordinates for this user
    sub_emp_nos = get_subordinate_emp_nos(cursor, emp_dict['emp_no'])

    # Fetch direct boss information if exists
    boss_info = None
    if emp_dict.get('reports_to_emp_no'):
        b = cursor.execute('SELECT emp_no, name, designation, hierarchy_role, avatar, email FROM employees WHERE emp_no = ?', (emp_dict['reports_to_emp_no'],)).fetchone()
        if b:
            boss_info = dict(b)

    conn.close()
    return jsonify({
        "success": True,
        "user": emp_dict,
        "is_enrolled": is_enrolled,
        "subordinate_emp_nos": sub_emp_nos,
        "subordinates_count": len(sub_emp_nos),
        "boss": boss_info
    })

# Employee Ingestion & Sync Endpoints
@auth_bp.route('/api/employees/sync', methods=['POST'])
def api_sync_employees():
    """
    Synchronizes employees from external TIEI Employee Details API.
    Can receive api_url & token in payload or read from environment variables.
    """
    body = request.get_json(silent=True) or {}
    api_url = (body.get('api_url') or getattr(config, 'TIEI_EMP_API_URL', '') or os.environ.get('TIEI_EMP_API_URL', '')).strip()
    api_token = body.get('api_token') or getattr(config, 'TIEI_EMP_API_KEY', '') or os.environ.get('TIEI_EMP_API_KEY', '')
    custom_headers = body.get('headers') or getattr(config, 'TIEI_EMP_API_HEADERS', {})
    dept_api_url = (body.get('dept_api_url') or getattr(config, 'TIEI_EMP_DEPT_API_URL', '') or os.environ.get('TIEI_EMP_DEPT_API_URL', '')).strip()
    dept_api_token = body.get('dept_api_token') or getattr(config, 'TIEI_EMP_DEPT_API_KEY', '') or os.environ.get('TIEI_EMP_DEPT_API_KEY', '')

    if not api_url:
        return jsonify({
            "success": False,
            "error": "No API URL provided. Please set TIEI_EMP_API_URL in your .env file."
        }), 400

    conn = get_db()
    try:
        result = fetch_and_sync_from_api(
            conn,
            api_url=api_url,
            auth_header=api_token,
            custom_headers=custom_headers,
            dept_api_url=dept_api_url or None,
            dept_auth_header=dept_api_token or None
        )
        conn.close()
        return jsonify(result)
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "error": str(e)}), 500

@auth_bp.route('/api/employees/import', methods=['POST'])
def api_import_employees():
    """
    Directly imports employee records from JSON payload (e.g. copied from Postman or uploaded .json).
    """
    payload = request.get_json(silent=True) or {}
    if payload is None:
        return jsonify({"success": False, "error": "Request body must be valid JSON"}), 400

    # Accept either list of records or dict with records/data array
    records = payload
    if isinstance(payload, dict):
        if 'records' in payload:
            records = payload['records']
        elif 'data' in payload:
            records = payload['data']
        elif 'employees' in payload:
            records = payload['employees']
        elif 'EMP_NO' in payload:
            records = [payload]

    if not isinstance(records, list):
        return jsonify({"success": False, "error": "JSON payload must contain an array of employee objects"}), 400

    conn = get_db()
    try:
        result = sync_employees_data(conn, records, source_label="Direct JSON Import")
        conn.close()
        return jsonify(result)
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "error": str(e)}), 500

@auth_bp.route('/api/employees/sync/status', methods=['GET'])
def api_sync_status():
    """
    Returns current synchronization status, total employees in DB, and latest sync timestamp.
    """
    conn = get_db()
    ensure_sync_columns(conn)
    cursor = conn.cursor()

    def _scalar(row, default=None):
        if not row:
            return default
        return list(row.values())[0] if isinstance(row, dict) else row[0]

    total_emps = _scalar(cursor.execute("SELECT COUNT(*) FROM employees").fetchone(), 0) or 0
    last_synced = _scalar(cursor.execute("SELECT MAX(last_synced_at) FROM employees").fetchone(), None)
    synced_count = _scalar(cursor.execute("SELECT COUNT(*) FROM employees WHERE last_synced_at IS NOT NULL").fetchone(), 0) or 0
    with_email_count = _scalar(cursor.execute("SELECT COUNT(*) FROM employees WHERE email IS NOT NULL AND email != ''").fetchone(), 0) or 0

    conn.close()
    return jsonify({
        "success": True,
        "total_employees": total_emps,
        "synced_employees": synced_count,
        "employees_with_email": with_email_count,
        "last_synced_at": last_synced or "Not synced yet",
        "configured_api_url": bool(getattr(config, 'TIEI_EMP_API_URL', '') or os.environ.get('TIEI_EMP_API_URL', ''))
    })

@auth_bp.route('/api/kaizens/sync', methods=['POST'])
def api_sync_kaizens():
    """
    Synchronizes suggestions / Kaizens from external TIEI API 2 using Bearer token,
    or ingests JSON array directly via {'records': [...]} payload.
    """
    body = request.get_json(silent=True)
    if isinstance(body, list):
        records = body
        conn = get_db()
        try:
            res = sync_kaizens_data(conn, records, source_label="Direct JSON Import")
            conn.close()
            return jsonify(res)
        except Exception as e:
            conn.close()
            return jsonify({"success": False, "error": str(e)}), 500

    body = body or {}
    if isinstance(body.get('records'), list):
        conn = get_db()
        try:
            res = sync_kaizens_data(conn, body['records'], source_label="Direct JSON Payload")
            conn.close()
            return jsonify(res)
        except Exception as e:
            conn.close()
            return jsonify({"success": False, "error": str(e)}), 500

    api_url = (body.get('api_url') or getattr(config, 'TIEI_KAIZEN_API_URL', '') or os.environ.get('TIEI_KAIZEN_API_URL', '')).strip()
    api_token = body.get('api_token') or getattr(config, 'TIEI_KAIZEN_API_KEY', '') or os.environ.get('TIEI_KAIZEN_API_KEY', '')
    custom_headers = body.get('headers') or getattr(config, 'TIEI_KAIZEN_API_HEADERS', {})

    if not api_url and not os.path.exists(getattr(config, 'KAIZEN_LOCAL_FALLBACK_FILE', '')):
        return jsonify({
            "success": False,
            "error": "No Kaizen API URL configured. Set TIEI_KAIZEN_API_URL and TIEI_KAIZEN_API_KEY in backend/.env."
        }), 400

    conn = get_db()
    try:
        res = fetch_and_sync_kaizens_from_api(
            conn,
            api_url=api_url or None,
            auth_header=api_token or None,
            custom_headers=custom_headers
        )
        conn.close()
        return jsonify(res)
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "error": str(e)}), 500

@auth_bp.route('/api/kaizens/sync/status', methods=['GET'])
def api_kaizen_sync_status():
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
    tot_row = cursor.execute("SELECT COUNT(*) FROM kaizen_requests").fetchone()
    last_row = cursor.execute("SELECT MAX(synced_at) FROM kaizen_requests").fetchone()
    sav_row = cursor.execute("SELECT COALESCE(SUM(total_cost), 0) FROM kaizen_requests").fetchone()
    total_cnt = (tot_row[0] if not isinstance(tot_row, dict) else list(tot_row.values())[0]) if tot_row else 0
    last_sync = (last_row[0] if not isinstance(last_row, dict) else list(last_row.values())[0]) if last_row else None
    total_sav = float((sav_row[0] if not isinstance(sav_row, dict) else list(sav_row.values())[0]) if sav_row else 0.0)
    conn.close()
    return jsonify({
        "success": True,
        "total_kaizens": total_cnt,
        "total_cost_savings_inr": round(total_sav, 2),
        "last_synced_at": last_sync or "Not synced yet",
        "configured_api_url": bool(getattr(config, 'TIEI_KAIZEN_API_URL', '') or os.environ.get('TIEI_KAIZEN_API_URL', '')),
        "has_bearer_token": bool(getattr(config, 'TIEI_KAIZEN_API_KEY', '') or os.environ.get('TIEI_KAIZEN_API_KEY', ''))
    })

# Subordinate-Aware Stats Endpoint
