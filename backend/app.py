import sqlite3
import os
import sys
import json
import time
import random
import threading
sys.path.insert(0, os.path.dirname(__file__))
import config
from flask import Flask, render_template, jsonify, request
from datetime import datetime, timedelta
from init_db import upgrade_and_seed_hierarchy, ensure_app_schema
from emp_sync import (
    sync_employees_data,
    fetch_and_sync_from_api,
    resolve_unknown_employee_from_api,
    start_background_sync_scheduler,
    ensure_sync_columns
)
from kaizen_sync import (
    sync_kaizens_data,
    fetch_and_sync_kaizens_from_api,
    APPROVED_KAIZEN_STATUSES
)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, '..', 'frontend'))
TEMPLATE_DIR = os.path.join(FRONTEND_DIR, 'templates')
STATIC_DIR = os.path.join(FRONTEND_DIR, 'static')
DB_PATH = os.path.join(BASE_DIR, 'tps_database.db')
UPLOAD_FOLDER = os.path.join(STATIC_DIR, 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
UPLOAD_AVATAR_FOLDER = os.path.join(UPLOAD_FOLDER, 'avatars')
os.makedirs(UPLOAD_AVATAR_FOLDER, exist_ok=True)

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['UPLOAD_AVATAR_FOLDER'] = UPLOAD_AVATAR_FOLDER
app.config['TEMPLATES_AUTO_RELOAD'] = True

from database import get_db

# Ensure schema migrations apply cleanly at startup
try:
    _init_conn = get_db()
    ensure_app_schema(_init_conn)
    _init_conn.close()
except Exception as _schema_err:
    print(f"[TIEI BACKEND NOTICE] Schema init check: {_schema_err}")

# TPS Role & Eligibility Constants
TPS_BASIC_ROLES = ('AE', 'TL')
TPS_ADVANCE_ROLES = ('GL', 'AM', 'DM')
TPS_ELIGIBLE_ROLES = ('AE', 'TL', 'GL', 'AM', 'DM')
ADMIN_ROLES = ('TPS_COORDINATOR', 'TPS_OFFICE', 'TRAINER')
ADMIN_EMP_NOS = ('TPS001', '25308', '25145', '25570')

def is_tps_admin_user(role=None, emp_no=None):
    if role and str(role).upper() in ADMIN_ROLES:
        return True
    if emp_no and str(emp_no).strip().upper() in ADMIN_EMP_NOS:
        return True
    return False

def is_emp_basic_certified(emp):
    role = emp.get('hierarchy_role')
    if int(emp.get('tps_basic_certified') or 0) == 1:
        return True
    return role in TPS_BASIC_ROLES and (int(emp.get('practitioner_certified') or 0) == 1 or int(emp.get('current_level') or 1) >= 2)

def is_emp_advance_certified(emp):
    role = emp.get('hierarchy_role')
    if int(emp.get('tps_advance_certified') or 0) == 1:
        return True
    return role in TPS_ADVANCE_ROLES and (int(emp.get('champion_certified') or 0) == 1 or int(emp.get('practitioner_certified') or 0) == 1 or int(emp.get('current_level') or 1) >= 2)

PLANT_MAP_ZONES = [
    {"zone_id": "TNGA_ASSY", "label": "TNGA ASSY", "sub_label": "TNGA Assembly & Line Supply"},
    {"zone_id": "GD", "label": "GD", "sub_label": "GD Production, Assy, QA & Engg"},
    {"zone_id": "TNGA_MC", "label": "TNGA M/C", "sub_label": "TNGA Head, Block & Crank Machining"},
    {"zone_id": "WAREHOUSE", "label": "Warehouse / W/H", "sub_label": "New Warehouse, PC & SCM"},
    {"zone_id": "DOJO", "label": "Dojo", "sub_label": "FST, Dojo Training & L&D"},
    {"zone_id": "UTILITY", "label": "Utility", "sub_label": "Utility, Facility & Safety"},
    {"zone_id": "D_CENTER", "label": "D Center", "sub_label": "Information Systems & Data Center"},
]

def map_working_area_to_zone(working_area):
    up = str(working_area or '').upper().strip()
    if not up:
        return 'GD'
    if 'DOJO' in up or 'LEARNING AND DEVELOPMENT' in up:
        return 'DOJO'
    if 'INFORMATION SYSTEMS' in up or 'D CENTER' in up or 'DATA CENTER' in up:
        return 'D_CENTER'
    if 'UTILITY' in up or 'INFRA' in up or 'FACILITY' in up or 'SAFETY' in up:
        return 'UTILITY'
    if 'TNGA' in up and any(k in up for k in ('ASSY', 'ASSEMBLY', 'LINE SUPPLY')):
        return 'TNGA_ASSY'
    if 'TNGA' in up and any(k in up for k in ('HEAD', 'CRANK', 'BLOCK', 'MACHINING')):
        return 'TNGA_MC'
    if any(k in up for k in ('LOGISTICS', 'SCM', 'PURCHASE', 'SERVICE PARTS', 'PC -', 'PC AND', 'WAREHOUSE', 'W/H', 'DOCK')):
        return 'WAREHOUSE'
    return 'GD'

DEPT_GROUPS = [
    ("Mfg", "Mfg"),
    ("Assembly", "Assembly"),
    ("Quality", "Quality"),
    ("Maint.", "Maintenance"),
    ("Logistics", "Logistics"),
    ("Support", "Support & Admin"),
]

def map_working_area_to_dept_group(working_area):
    up = str(working_area or '').upper().strip()
    if not up:
        return 'Support'
    if any(k in up for k in ('LOGISTICS', 'PC -', 'PC AND', 'SCM', 'PURCHASE', 'SERVICE PARTS', 'LINE SUPPLY')):
        return 'Logistics'
    if any(k in up for k in ('QC', 'QE', 'SQE', 'QUALITY')):
        return 'Quality'
    if any(k in up for k in ('MAINTENANCE', 'TOOL MGMT', 'DIE MAINTENANCE', 'UTILITY', 'INFRA', 'FACILITY')):
        return 'Maint.'
    if any(k in up for k in ('ASSY', 'ASSEMBLY')):
        return 'Assembly'
    if any(k in up for k in ('ENG-PROD', 'TNGA - HEAD', 'TNGA - BLOCK', 'TNGA - CRANK', 'TNGA - MACHINING', 'PRODUCTION', 'MANUFACTURING', 'PE -', 'PE-', 'PLANT ENGINEERING', 'SHOP FLOOR')):
        return 'Mfg'
    return 'Support'

def _scheduled_kaizen_sync(conn):
    if getattr(config, 'TIEI_KAIZEN_API_URL', ''):
        res = fetch_and_sync_kaizens_from_api(conn)
        print(
            f"[TIEI KAIZEN SYNC BACKGROUND] Periodic sync complete: "
            f"{res.get('valid_processed')} processed ({res.get('new_inserted')} new, {res.get('updated')} updated)."
        )


# Launch automatic background synchronization scheduler (API 1: Employees, API 2: Kaizens)
start_background_sync_scheduler(get_db, extra_sync_fns=[_scheduled_kaizen_sync])

# Auto-sync on startup if enabled and configured in backend/config.py or .env
_emp_startup_ready = bool(config.TIEI_EMP_API_URL or os.path.exists(getattr(config, 'LOCAL_FALLBACK_FILE', '')))
_kaizen_startup_ready = bool(
    getattr(config, 'TIEI_KAIZEN_API_URL', '') or os.path.exists(getattr(config, 'KAIZEN_LOCAL_FALLBACK_FILE', ''))
)
if config.AUTO_SYNC_ON_STARTUP and (_emp_startup_ready or _kaizen_startup_ready):
    def initial_startup_sync():
        if _emp_startup_ready:
            try:
                print("[TIEI BACKEND] Auto-connecting to Employee Details API (API 1) on startup...")
                conn = get_db()
                res = fetch_and_sync_from_api(conn)
                conn.close()
                print(
                    f"[TIEI BACKEND] API 1 sync completed: {res.get('valid_processed')} records "
                    f"({res.get('new_inserted')} new, {res.get('updated')} updated)."
                )
            except Exception as e:
                print(f"[TIEI BACKEND NOTICE] API 1 startup sync skipped: {e}")

        if _kaizen_startup_ready:
            try:
                print("[TIEI BACKEND] Auto-connecting to Suggestions / Kaizen API (API 2) on startup...")
                conn = get_db()
                res = fetch_and_sync_kaizens_from_api(conn)
                conn.close()
                print(
                    f"[TIEI BACKEND] API 2 sync completed: {res.get('valid_processed')} records "
                    f"({res.get('new_inserted')} new, {res.get('updated')} updated)."
                )
            except Exception as e:
                print(f"[TIEI BACKEND NOTICE] API 2 startup sync skipped: {e}")

    threading.Thread(target=initial_startup_sync, daemon=True, name="TIEI_Startup_Sync").start()

# Helper: Find all recursive subordinates for an employee in the plant hierarchy
def get_subordinate_emp_nos(cursor, supervisor_emp_no):
    subordinates = []
    current_layer = [supervisor_emp_no]
    visited = {supervisor_emp_no}
    while current_layer:
        placeholders = ','.join(['?'] * len(current_layer))
        rows = cursor.execute(
            f"SELECT emp_no FROM employees WHERE reports_to_emp_no IN ({placeholders})",
            current_layer
        ).fetchall()
        next_layer = []
        for r in rows:
            val = r['emp_no'] if isinstance(r, dict) else r[0]
            if val and val not in visited:
                visited.add(val)
                subordinates.append(val)
                next_layer.append(val)
        if not next_layer:
            break
        current_layer = next_layer
    return subordinates

# 21 Kaizen Viewpoints Master Data
KVP_MASTER = [
    {"id": 1, "category": "Muri", "subcategory": "Cycle Time", "name": "Average cycle time more than Takt time", "desc": "Line bottleneck where operator cycle exceeds designated takt time"},
    {"id": 2, "category": "Muri", "subcategory": "Mistake Proofing", "name": "Poor Pokayoke setting", "desc": "Inadequate sensors, limits, or fool-proofing causing operator strain"},
    {"id": 3, "category": "Muri", "subcategory": "Ergonomics", "name": "Poor ergonomics", "desc": "Heavy lifting, awkward posture, or repetitive stress causing physical fatigue"},
    {"id": 4, "category": "Mura", "subcategory": "Variability", "name": "Each model has different cycle time", "desc": "Fluctuating work content between variant batches creating line imbalance"},
    {"id": 5, "category": "Mura", "subcategory": "Obstacles", "name": "Various Obstacles While working", "desc": "Intermittent disruptions, chip entanglement, missing tools"},
    {"id": 6, "category": "Muda", "subcategory": "Repair", "name": "Repair / Rework process", "desc": "Secondary manual rework, filing, weld touch-up or defect correction"},
    {"id": 7, "category": "Muda", "subcategory": "Overproduction", "name": "Advance production", "desc": "Making parts before required by downstream process or exceeding batch limit"},
    {"id": 8, "category": "Muda", "subcategory": "Processing", "name": "Double Job / Over inspection", "desc": "Redundant visual checks, duplicate handling, over-tightened specs"},
    {"id": 9, "category": "Muda", "subcategory": "Conveyance", "name": "Long distance of transportation", "desc": "Excessive travel distance between machining stations or storage"},
    {"id": 10, "category": "Muda", "subcategory": "Conveyance", "name": "Many conveyance methods per route", "desc": "Mixing carts, tuggers, forklifts, and manual carry on a single route"},
    {"id": 11, "category": "Muda", "subcategory": "Stock", "name": "Over necessary stock", "desc": "Excessive WIP buffers, raw materials, or finished engine blocks in aisles"},
    {"id": 12, "category": "Muda", "subcategory": "Motion", "name": "Many times of returning", "desc": "Operator walking back and forth to retrieve parts, tools, or gages"},
    {"id": 13, "category": "Muda", "subcategory": "Motion", "name": "Many working position change", "desc": "Frequent repositioning, bending, stretching, or reaching beyond envelope"},
    {"id": 14, "category": "Muda", "subcategory": "Motion", "name": "Part area larger than working area", "desc": "Parts bin layout forces unnatural reaching or extended walking"},
    {"id": 15, "category": "Muda", "subcategory": "Motion", "name": "Poor work posture", "desc": "Stooping, squatting, or working with raised arms"},
    {"id": 16, "category": "Muda", "subcategory": "Motion", "name": "Double handling", "desc": "Putting down a part and picking it up again instead of direct transfer"},
    {"id": 17, "category": "Muda", "subcategory": "Motion", "name": "Change Direction of Part", "desc": "Rotating or reorienting parts multiple times before fixture loading"},
    {"id": 18, "category": "Muda", "subcategory": "Waiting", "name": "Process interference", "desc": "Waiting for upstream station or logistics delivery"},
    {"id": 19, "category": "Muda", "subcategory": "Waiting", "name": "Poor relation between man - machine time", "desc": "Operator standing idle watching machine run auto cycle"},
    {"id": 20, "category": "Muda", "subcategory": "Waiting", "name": "Average cycle time less than Takt time", "desc": "Starving line or idle wait due to uneven workload allocation"},
    {"id": 21, "category": "Others", "subcategory": "Environment", "name": "Others (Gemba 5S & Environment)", "desc": "Lighting, noise, oil mist, chip accumulation, general worksite improvements"}
]

# Enterprise Plant Hierarchy Roles Master
HIERARCHY_CONFIG = [
    {
        "rank": 1, "role": "Manager", "title": "1) Section Manager / HOD",
        "description": "Full Section Oversight: Evaluates all DMs, AMs, GLs, TLs, and AEs",
        "demo_emp_no": "MGR001", "demo_name": "SECTION HEAD", "icon": "fa-user-tie",
        "color": "rose", "badge_bg": "bg-rose-600"
    },
    {
        "rank": 2, "role": "DM", "title": "2) Deputy Manager (TPS Advance)",
        "description": "Department Leadership: Eligible for TPS Advance & views team competency graphs",
        "demo_emp_no": "25646", "demo_name": "DEPUTY MANAGER", "icon": "fa-building-user",
        "color": "violet", "badge_bg": "bg-violet-600"
    },
    {
        "rank": 3, "role": "AM", "title": "3) Assistant Manager (TPS Advance)",
        "description": "Area Operations: Eligible for TPS Advance & supervises GLs, TLs, and AEs",
        "demo_emp_no": "AM001", "demo_name": "ASSISTANT MANAGER", "icon": "fa-award",
        "color": "indigo", "badge_bg": "bg-indigo-600"
    },
    {
        "rank": 4, "role": "GL", "title": "4) Group Leader (TPS Advance)",
        "description": "Shift & Line In-charge: Eligible for TPS Advance & guides TLs and AEs",
        "demo_emp_no": "GL001", "demo_name": "GROUP LEADER", "icon": "fa-users-gear",
        "color": "blue", "badge_bg": "bg-blue-600"
    },
    {
        "rank": 5, "role": "TL", "title": "5) Team Leader (TPS Basics)",
        "description": "Cell & Station Lead: Eligible for TPS Basics & oversees Associate Engineers",
        "demo_emp_no": "50031", "demo_name": "TEAM LEADER", "icon": "fa-screwdriver-wrench",
        "color": "emerald", "badge_bg": "bg-emerald-600"
    },
    {
        "rank": 6, "role": "AE", "title": "6) Associate Engineer (TPS Basics)",
        "description": "Shopfloor Associate: Eligible for TPS Basics training batches",
        "demo_emp_no": "70201", "demo_name": "ASSOCIATE ENGINEER", "icon": "fa-helmet-safety",
        "color": "purple", "badge_bg": "bg-purple-600"
    },
    {
        "rank": 7, "role": "TPS_COORDINATOR", "title": "7) TPS Coordinator (Admin)",
        "description": "Plant Competency Admin: Schedules Batches, Attendance & Certifications",
        "demo_emp_no": "TPS001", "demo_name": "TPS COORDINATOR", "icon": "fa-laptop-code",
        "color": "amber", "badge_bg": "bg-[#EA7625]"
    }
]

@app.route('/')
def index():
    return render_template('index.html')

@app.route('/api/viewpoints_21')
def get_viewpoints():
    return jsonify(KVP_MASTER)

@app.route('/api/hierarchy_roles')
def get_hierarchy_roles():
    return jsonify(HIERARCHY_CONFIG)

# Authentication & Hierarchy Sign-In
@app.route('/api/login', methods=['POST'])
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

    # 5. Substring match by employee name
    if not emp:
        name_query = clean_id.split('@')[0].strip()
        emp = cursor.execute('SELECT * FROM employees WHERE UPPER(name) LIKE ?', (f'%{name_query.upper()}%',)).fetchone()

    if not emp:
        # Dynamic fallback: if associate is not found locally, auto-query external API from backend in real-time
        fresh_emp = resolve_unknown_employee_from_api(conn, raw_input)
        if fresh_emp:
            emp = fresh_emp

    if not emp:
        conn.close()
        return jsonify({"success": False, "error": f"Employee ID or account '{raw_input}' not found in TIEI plant records"}), 404

    emp_dict = dict(emp)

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
@app.route('/api/employees/sync', methods=['POST'])
def api_sync_employees():
    """
    Synchronizes employees from external TIEI Employee Details API.
    Can receive api_url & token in payload or read from environment variables.
    """
    body = request.get_json(silent=True) or {}
    api_url = (body.get('api_url') or getattr(config, 'TIEI_EMP_API_URL', '') or os.environ.get('TIEI_EMP_API_URL', '')).strip()
    api_token = body.get('api_token') or getattr(config, 'TIEI_EMP_API_KEY', '') or os.environ.get('TIEI_EMP_API_KEY', '')
    custom_headers = body.get('headers') or getattr(config, 'TIEI_EMP_API_HEADERS', {})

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
            custom_headers=custom_headers
        )
        conn.close()
        return jsonify(result)
    except Exception as e:
        conn.close()
        return jsonify({"success": False, "error": str(e)}), 500

@app.route('/api/employees/import', methods=['POST'])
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

@app.route('/api/employees/sync/status', methods=['GET'])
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

@app.route('/api/kaizens/sync', methods=['POST'])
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

@app.route('/api/kaizens/sync/status', methods=['GET'])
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
@app.route('/api/stats')
def get_stats():
    supervisor = request.args.get('supervisor') or request.args.get('current_user') or request.args.get('emp_no')
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    can_view_graphs = True
    is_admin = False
    allowed_emp_nos = None
    viewer_role = "ADMIN"
    viewer_name = "TPS Administration"

    if supervisor:
        sup_clean = str(supervisor).strip()
        user_row = cursor.execute(
            "SELECT emp_no, name, hierarchy_role, hierarchy_rank FROM employees WHERE UPPER(emp_no) = ?",
            (sup_clean.upper(),)
        ).fetchone()
        if user_row:
            u_role = user_row['hierarchy_role'] if isinstance(user_row, dict) else user_row[2]
            u_rank = user_row['hierarchy_rank'] if isinstance(user_row, dict) else user_row[3]
            viewer_name = user_row['name'] if isinstance(user_row, dict) else user_row[1]
            viewer_role = u_role

            if is_tps_admin_user(u_role, sup_clean):
                is_admin = True
                can_view_graphs = True
                allowed_emp_nos = None
            elif u_role in ('Manager', 'DM', 'AM') or (u_rank is not None and int(u_rank) <= 3):
                # Above GL level (Manager, DM, AM): graphs visible, scoped strictly to recursive subordinates
                can_view_graphs = True
                is_admin = False
                sub_nos = get_subordinate_emp_nos(cursor, user_row['emp_no'] if isinstance(user_row, dict) else user_row[0])
                allowed_emp_nos = [user_row['emp_no'] if isinstance(user_row, dict) else user_row[0]] + sub_nos
            else:
                # GL, TL, AE: graphs hidden
                can_view_graphs = False
                is_admin = False
                sub_nos = get_subordinate_emp_nos(cursor, user_row['emp_no'] if isinstance(user_row, dict) else user_row[0])
                allowed_emp_nos = [user_row['emp_no'] if isinstance(user_row, dict) else user_row[0]] + sub_nos
        elif is_tps_admin_user(None, sup_clean):
            is_admin = True
            can_view_graphs = True
            allowed_emp_nos = None

    scope_where = ""
    params = []
    if allowed_emp_nos is not None:
        placeholders = ','.join(['?'] * len(allowed_emp_nos))
        scope_where = f" WHERE emp_no IN ({placeholders})"
        params = list(allowed_emp_nos)

    scoped_rows = cursor.execute(
        f"""SELECT id, emp_no, name, working_area, hierarchy_role, hierarchy_rank,
                   current_level, training_status, assignment_status,
                   practitioner_certified, champion_certified,
                   COALESCE(tps_basic_certified, 0) as tps_basic_certified,
                   COALESCE(tps_advance_certified, 0) as tps_advance_certified,
                   kaizens_submitted, kaizens_approved, cost_savings_inr, kpi_score
            FROM employees{scope_where}""",
        params
    ).fetchall()
    scoped_emps = [dict(r) for r in scoped_rows]
    # Only AE through DM (AE1-AE3, Z10-Z12, Z21-Z23, Z31) are participants in the TPS program;
    # roles above DM (Manager/GM/VP/MD) monitor performance and are excluded from program counts.
    program_emps = [e for e in scoped_emps if e.get('hierarchy_role') in TPS_ELIGIBLE_ROLES]

    total_emps = len(program_emps)
    trained_emps = sum(1 for e in program_emps if (e.get('training_status') or 0) >= 2)
    assignments_sub = sum(1 for e in program_emps if (e.get('assignment_status') or 0) >= 1)

    # TPS Basics (AE & TL) and TPS Advance (GL, AM, DM) strictly isolated aggregations
    ae_emps = [e for e in scoped_emps if e.get('hierarchy_role') == 'AE']
    tl_emps = [e for e in scoped_emps if e.get('hierarchy_role') == 'TL']
    basic_pool = ae_emps + tl_emps
    ae_cert = sum(1 for e in ae_emps if is_emp_basic_certified(e))
    tl_cert = sum(1 for e in tl_emps if is_emp_basic_certified(e))
    basic_certified_count = ae_cert + tl_cert
    basic_pct = round((basic_certified_count / len(basic_pool) * 100), 1) if basic_pool else 0.0

    # Department breakdown strictly for TPS Basics (AE & TL ONLY)
    basic_dept_map = {
        k: {
            "key": k, "department": label, "total": 0, "training_completed": 0,
            "certified": 0, "pending": 0,
            "ae_total": 0, "ae_certified": 0,
            "tl_total": 0, "tl_certified": 0
        } for k, label in DEPT_GROUPS
    }
    for e in basic_pool:
        dk = map_working_area_to_dept_group(e.get('working_area'))
        b = basic_dept_map[dk]
        b["total"] += 1
        if (e.get('training_status') or 0) >= 2:
            b["training_completed"] += 1
        is_c = is_emp_basic_certified(e)
        if is_c:
            b["certified"] += 1
        else:
            b["pending"] += 1
        if e.get('hierarchy_role') == 'AE':
            b["ae_total"] += 1
            if is_c:
                b["ae_certified"] += 1
        elif e.get('hierarchy_role') == 'TL':
            b["tl_total"] += 1
            if is_c:
                b["tl_certified"] += 1

    basic_dept_list = [basic_dept_map[k] for k, _ in DEPT_GROUPS if basic_dept_map[k]["total"] > 0]
    basic_totals_row = {
        "department": "Total",
        "total": sum(x["total"] for x in basic_dept_list),
        "training_completed": sum(x["training_completed"] for x in basic_dept_list),
        "certified": sum(x["certified"] for x in basic_dept_list),
        "pending": sum(x["pending"] for x in basic_dept_list),
        "ae_total": len(ae_emps),
        "ae_certified": ae_cert,
        "tl_total": len(tl_emps),
        "tl_certified": tl_cert
    }

    gl_emps = [e for e in scoped_emps if e.get('hierarchy_role') == 'GL']
    am_emps = [e for e in scoped_emps if e.get('hierarchy_role') == 'AM']
    dm_emps = [e for e in scoped_emps if e.get('hierarchy_role') == 'DM']
    advance_pool = gl_emps + am_emps + dm_emps
    gl_adv_cert = sum(1 for e in gl_emps if is_emp_advance_certified(e))
    am_adv_cert = sum(1 for e in am_emps if is_emp_advance_certified(e))
    dm_adv_cert = sum(1 for e in dm_emps if is_emp_advance_certified(e))
    advance_certified_count = gl_adv_cert + am_adv_cert + dm_adv_cert
    advance_pct = round((advance_certified_count / len(advance_pool) * 100), 1) if advance_pool else 0.0

    # Department breakdown strictly for TPS Advance (GL, AM, DM ONLY)
    adv_dept_map = {
        k: {
            "key": k, "department": label, "total": 0, "training_completed": 0,
            "certified": 0, "pending": 0,
            "gl_total": 0, "gl_certified": 0,
            "am_total": 0, "am_certified": 0,
            "dm_total": 0, "dm_certified": 0
        } for k, label in DEPT_GROUPS
    }
    for e in advance_pool:
        dk = map_working_area_to_dept_group(e.get('working_area'))
        a = adv_dept_map[dk]
        a["total"] += 1
        if (e.get('training_status') or 0) >= 2:
            a["training_completed"] += 1
        is_c = is_emp_advance_certified(e)
        if is_c:
            a["certified"] += 1
        else:
            a["pending"] += 1
        r = e.get('hierarchy_role')
        if r == 'GL':
            a["gl_total"] += 1
            if is_c:
                a["gl_certified"] += 1
        elif r == 'AM':
            a["am_total"] += 1
            if is_c:
                a["am_certified"] += 1
        elif r == 'DM':
            a["dm_total"] += 1
            if is_c:
                a["dm_certified"] += 1

    adv_dept_list = [adv_dept_map[k] for k, _ in DEPT_GROUPS if adv_dept_map[k]["total"] > 0]
    adv_totals_row = {
        "department": "Total",
        "total": sum(x["total"] for x in adv_dept_list),
        "training_completed": sum(x["training_completed"] for x in adv_dept_list),
        "certified": sum(x["certified"] for x in adv_dept_list),
        "pending": sum(x["pending"] for x in adv_dept_list),
        "gl_total": len(gl_emps),
        "gl_certified": gl_adv_cert,
        "am_total": len(am_emps),
        "am_certified": am_adv_cert,
        "dm_total": len(dm_emps),
        "dm_certified": dm_adv_cert
    }

    practitioner_certs = basic_certified_count
    champion_certs = advance_certified_count
    total_certified = sum(1 for e in program_emps if is_emp_basic_certified(e) or is_emp_advance_certified(e))

    total_kaizens_sub = sum((e.get('kaizens_submitted') or 0) for e in program_emps)
    total_kaizens_app = sum((e.get('kaizens_approved') or 0) for e in program_emps)
    total_savings = sum((e.get('cost_savings_inr') or 0) for e in program_emps)
    avg_kpi = round(sum((e.get('kpi_score') or 70.0) for e in program_emps) / total_emps, 1) if total_emps > 0 else 70.0

    # Active batches count
    batch_count_row = cursor.execute("SELECT COUNT(*) FROM training_batches").fetchone()
    active_batches_count = (batch_count_row[0] if not isinstance(batch_count_row, dict) else list(batch_count_row.values())[0]) if batch_count_row else 0

    # Level & Role counts
    level_stats = {}
    role_stats = {}
    area_agg = {}
    for e in program_emps:
        lvl = e.get('current_level') or 1
        level_stats[lvl] = level_stats.get(lvl, 0) + 1
        r = e.get('hierarchy_role') or 'AE'
        role_stats[r] = role_stats.get(r, 0) + 1
        wa = e.get('working_area') or 'GD'
        if wa not in area_agg:
            area_agg[wa] = {"working_area": wa, "total": 0, "basic_certified": 0, "advance_certified": 0, "certified": 0, "kpi_sum": 0.0}
        area_agg[wa]["total"] += 1
        is_b = is_emp_basic_certified(e)
        is_a = is_emp_advance_certified(e)
        if is_b:
            area_agg[wa]["basic_certified"] += 1
        if is_a:
            area_agg[wa]["advance_certified"] += 1
        if is_b or is_a:
            area_agg[wa]["certified"] += 1
        area_agg[wa]["kpi_sum"] += float(e.get('kpi_score') or 70.0)

    area_stats = []
    for wa, info in sorted(area_agg.items(), key=lambda kv: kv[1]["total"], reverse=True)[:12]:
        area_stats.append({
            "working_area": wa,
            "total": info["total"],
            "basic_certified": info["basic_certified"],
            "advance_certified": info["advance_certified"],
            "certified": info["certified"],
            "avg_kpi": round(info["kpi_sum"] / info["total"], 1) if info["total"] else 70.0
        })

    # Plant Layout Map Zone Aggregation
    zone_agg = {
        z["zone_id"]: {
            "zone_id": z["zone_id"],
            "label": z["label"],
            "sub_label": z["sub_label"],
            "total_employees": 0,
            "eligible_basic": 0,
            "eligible_advance": 0,
            "basic_certified": 0,
            "advance_certified": 0,
            "departments": set()
        } for z in PLANT_MAP_ZONES
    }
    for e in program_emps:
        zid = map_working_area_to_zone(e.get('working_area'))
        zdata = zone_agg[zid]
        zdata["total_employees"] += 1
        zdata["departments"].add(e.get('working_area') or 'GD')
        if e.get('hierarchy_role') in TPS_BASIC_ROLES:
            zdata["eligible_basic"] += 1
        if e.get('hierarchy_role') in TPS_ADVANCE_ROLES:
            zdata["eligible_advance"] += 1
        if is_emp_basic_certified(e):
            zdata["basic_certified"] += 1
        if is_emp_advance_certified(e):
            zdata["advance_certified"] += 1

    plant_map_stats = []
    for z in PLANT_MAP_ZONES:
        zd = zone_agg[z["zone_id"]]
        plant_map_stats.append({
            "zone_id": zd["zone_id"],
            "label": zd["label"],
            "sub_label": zd["sub_label"],
            "total_employees": zd["total_employees"],
            "eligible_basic": zd["eligible_basic"],
            "eligible_advance": zd["eligible_advance"],
            "basic_certified": zd["basic_certified"],
            "advance_certified": zd["advance_certified"],
            "department_count": len(zd["departments"])
        })

    # Department-wise Competency breakdown mapped to Plant Layout Zones
    dept_stats = []
    for zm in plant_map_stats:
        tot = zm["total_employees"]
        cert = zm["basic_certified"] + zm["advance_certified"]
        pct = round((cert / tot * 100), 1) if tot > 0 else 0.0
        dept_stats.append({
            "department": zm["label"],
            "total": tot,
            "basic_certified": zm["basic_certified"],
            "advance_certified": zm["advance_certified"],
            "certified": cert,
            "percentage": pct
        })

    # Month vs Month Certifications (category-separated & cross-DB compatible)
    month_names = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    basic_month_counts = {f"{i:02d}": 0 for i in range(1, 13)}
    adv_month_counts = {f"{i:02d}": 0 for i in range(1, 13)}
    all_month_counts = {f"{i:02d}": 0 for i in range(1, 13)}

    cert_sql = """
        SELECT c.issue_date, c.level_name, e.hierarchy_role
        FROM certifications c
        JOIN employees e ON c.emp_id = e.id
        WHERE c.issue_date LIKE ?
    """
    cert_params = ['2026-%']
    if allowed_emp_nos is not None:
        placeholders = ','.join(['?'] * len(allowed_emp_nos))
        cert_sql += f" AND e.emp_no IN ({placeholders})"
        cert_params.extend(list(allowed_emp_nos))
    cert_rows = cursor.execute(cert_sql, cert_params).fetchall()
    for r in cert_rows:
        d_str = str((r['issue_date'] if isinstance(r, dict) else r[0]) or '')
        lvl_str = str((r['level_name'] if isinstance(r, dict) else r[1]) or '')
        r_role = str((r['hierarchy_role'] if isinstance(r, dict) else r[2]) or '')
        if len(d_str) >= 7 and d_str[5:7] in all_month_counts:
            m_key = d_str[5:7]
            all_month_counts[m_key] += 1
            if r_role in TPS_ADVANCE_ROLES or 'Advance' in lvl_str or 'Level 3' in lvl_str:
                adv_month_counts[m_key] += 1
            elif r_role in TPS_BASIC_ROLES or 'Basic' in lvl_str or 'Level 2' in lvl_str:
                basic_month_counts[m_key] += 1

    # Display FY26 Apr-Dec if Q1 (Jan-Mar) is zero, or full Jan-Dec if Q1 certifications exist
    has_q1 = any(all_month_counts[m] > 0 for m in ("01", "02", "03"))
    active_month_keys = [f"{i:02d}" for i in range(1, 13)] if has_q1 else [f"{i:02d}" for i in range(4, 13)]
    active_month_labels = [month_names[int(m) - 1] for m in active_month_keys]

    monthly_basic = [basic_month_counts[m] for m in active_month_keys]
    monthly_adv = [adv_month_counts[m] for m in active_month_keys]
    monthly_certified = [all_month_counts[m] for m in active_month_keys]
    cum = 0
    cumulative_certified = []
    for c_val in monthly_certified:
        cum += c_val
        cumulative_certified.append(cum)

    month_stats = {
        "months": active_month_labels,
        "certified_each_month": monthly_certified,
        "cumulative_certified": cumulative_certified
    }

    tps_basic_stats = {
        "total_eligible": len(basic_pool),
        "certified": basic_certified_count,
        "pending": len(basic_pool) - basic_certified_count,
        "percentage": basic_pct,
        "roles": [
            {
                "role": "AE", "label": "Associate Engineer (AE)", "short": "AE Certification",
                "total": len(ae_emps), "certified": ae_cert, "pending": len(ae_emps) - ae_cert,
                "percentage": round((ae_cert / len(ae_emps) * 100), 1) if ae_emps else 0.0
            },
            {
                "role": "TL", "label": "Team Leader (TL)", "short": "TL Certification",
                "total": len(tl_emps), "certified": tl_cert, "pending": len(tl_emps) - tl_cert,
                "percentage": round((tl_cert / len(tl_emps) * 100), 1) if tl_emps else 0.0
            }
        ],
        "dept_breakdown": basic_dept_list,
        "totals_row": basic_totals_row,
        "monthly": {"months": active_month_labels, "certified": monthly_basic}
    }

    tps_advance_stats = {
        "total_eligible": len(advance_pool),
        "certified": advance_certified_count,
        "pending": len(advance_pool) - advance_certified_count,
        "percentage": advance_pct,
        "roles": [
            {
                "role": "GL", "label": "Group Leader (GL)", "short": "GL Certification",
                "total": len(gl_emps), "certified": gl_adv_cert, "pending": len(gl_emps) - gl_adv_cert,
                "percentage": round((gl_adv_cert / len(gl_emps) * 100), 1) if gl_emps else 0.0
            },
            {
                "role": "AM", "label": "Assistant Manager (AM)", "short": "AM Certification",
                "total": len(am_emps), "certified": am_adv_cert, "pending": len(am_emps) - am_adv_cert,
                "percentage": round((am_adv_cert / len(am_emps) * 100), 1) if am_emps else 0.0
            },
            {
                "role": "DM", "label": "Deputy Manager (DM)", "short": "DM Certification",
                "total": len(dm_emps), "certified": dm_adv_cert, "pending": len(dm_emps) - dm_adv_cert,
                "percentage": round((dm_adv_cert / len(dm_emps) * 100), 1) if dm_emps else 0.0
            }
        ],
        "dept_breakdown": adv_dept_list,
        "totals_row": adv_totals_row,
        "monthly": {"months": active_month_labels, "certified": monthly_adv}
    }

    conn.close()

    return jsonify({
        "can_view_graphs": can_view_graphs,
        "is_admin": is_admin,
        "scope": "ALL" if allowed_emp_nos is None else "SUBORDINATES",
        "scoped_count": len(allowed_emp_nos) if allowed_emp_nos else total_emps,
        "viewer_name": viewer_name,
        "viewer_role": viewer_role,
        "total_employees": total_emps,
        "trained_employees": trained_emps,
        "assignments_submitted": assignments_sub,
        "basic_certified_count": basic_certified_count,
        "advance_certified_count": advance_certified_count,
        "total_certified": total_certified,
        "active_batches_count": active_batches_count,
        "practitioners_certified": practitioner_certs,
        "champions_certified": champion_certs,
        "total_kaizens_submitted": total_kaizens_sub,
        "total_kaizens_approved": total_kaizens_app,
        "total_cost_savings_inr": total_savings,
        "avg_kpi_score": avg_kpi,
        "area_stats": area_stats,
        "level_stats": level_stats,
        "role_stats": role_stats,
        "tps_basic_stats": tps_basic_stats,
        "tps_advance_stats": tps_advance_stats,
        "plant_map_stats": plant_map_stats,
        "dept_stats": dept_stats,
        "month_stats": month_stats
    })

@app.route('/api/plant_map/zone/<zone_id>')
def get_plant_map_zone_drilldown(zone_id):
    """
    Drill-through endpoint for any Plant Layout Map zone.
    Returns certified associates (green TPS Basic & orange TPS Advance),
    per-department breakdown, and eligible headcount scoped to viewer role.
    """
    zone_key = str(zone_id or '').upper()
    category_filter = str(request.args.get('category', 'all')).lower()
    supervisor = request.args.get('supervisor') or request.args.get('emp_no')

    zone_meta = next((z for z in PLANT_MAP_ZONES if z['zone_id'] == zone_key), None)
    if not zone_meta:
        return jsonify({"error": f"Unknown map zone '{zone_id}'"}), 404

    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    allowed_emp_nos = None
    if supervisor:
        sup_clean = str(supervisor).strip()
        user_row = cursor.execute(
            "SELECT emp_no, hierarchy_role, hierarchy_rank FROM employees WHERE UPPER(emp_no) = ?",
            (sup_clean.upper(),)
        ).fetchone()
        if user_row:
            u_role = user_row['hierarchy_role'] if isinstance(user_row, dict) else user_row[1]
            u_emp = user_row['emp_no'] if isinstance(user_row, dict) else user_row[0]
            if not is_tps_admin_user(u_role, u_emp):
                sub_nos = get_subordinate_emp_nos(cursor, u_emp)
                allowed_emp_nos = [u_emp] + sub_nos

    scope_where = ""
    params = []
    if allowed_emp_nos is not None:
        placeholders = ','.join(['?'] * len(allowed_emp_nos))
        scope_where = f" WHERE emp_no IN ({placeholders})"
        params = list(allowed_emp_nos)

    rows = cursor.execute(
        f"""SELECT id, emp_no, name, working_area, designation, hierarchy_role, boss_name,
                   current_level, practitioner_certified, champion_certified,
                   COALESCE(tps_basic_certified, 0) as tps_basic_certified,
                   COALESCE(tps_advance_certified, 0) as tps_advance_certified
            FROM employees{scope_where}
            ORDER BY hierarchy_rank ASC, name ASC""",
        params
    ).fetchall()

    # Load latest certification info per emp_id
    cert_rows = cursor.execute("SELECT emp_id, cert_no, level_name, issue_date, batch_code FROM certifications ORDER BY id DESC").fetchall()
    cert_by_emp = {}
    for cr in cert_rows:
        cd = dict(cr)
        if cd['emp_id'] not in cert_by_emp:
            cert_by_emp[cd['emp_id']] = cd

    certified_associates = []
    area_map = {}
    total_employees = 0
    eligible_basic = 0
    eligible_advance = 0
    basic_count = 0
    advance_count = 0

    for r in rows:
        e = dict(r)
        if e.get('hierarchy_role') not in TPS_ELIGIBLE_ROLES:
            continue
        if map_working_area_to_zone(e.get('working_area')) != zone_key:
            continue

        total_employees += 1
        wa = e.get('working_area') or 'GD'
        if wa not in area_map:
            area_map[wa] = {
                "working_area": wa,
                "total": 0,
                "eligible_basic": 0,
                "eligible_advance": 0,
                "basic_certified": 0,
                "advance_certified": 0
            }
        area_map[wa]["total"] += 1

        if e.get('hierarchy_role') in TPS_BASIC_ROLES:
            eligible_basic += 1
            area_map[wa]["eligible_basic"] += 1
        if e.get('hierarchy_role') in TPS_ADVANCE_ROLES:
            eligible_advance += 1
            area_map[wa]["eligible_advance"] += 1

        is_b = is_emp_basic_certified(e)
        is_a = is_emp_advance_certified(e)
        if is_b:
            basic_count += 1
            area_map[wa]["basic_certified"] += 1
        if is_a:
            advance_count += 1
            area_map[wa]["advance_certified"] += 1

        include = False
        tps_cat = None
        if category_filter == 'basic' and is_b:
            include = True
            tps_cat = 'TPS Basics'
        elif category_filter == 'advance' and is_a:
            include = True
            tps_cat = 'TPS Advance'
        elif category_filter == 'all' and (is_b or is_a):
            include = True
            tps_cat = 'TPS Advance' if is_a else 'TPS Basics'

        if include:
            cinfo = cert_by_emp.get(e['id'], {})
            certified_associates.append({
                "id": e['id'],
                "emp_no": e['emp_no'],
                "name": e['name'],
                "hierarchy_role": e['hierarchy_role'],
                "designation": e['designation'],
                "working_area": wa,
                "boss_name": e.get('boss_name') or '-',
                "tps_category": tps_cat,
                "cert_no": cinfo.get('cert_no') or f"TIEI/TPS/{e['emp_no']}",
                "issue_date": cinfo.get('issue_date') or '-',
                "batch_code": cinfo.get('batch_code') or '-'
            })

    area_summary = sorted(area_map.values(), key=lambda x: (x['basic_certified'] + x['advance_certified'], x['total']), reverse=True)
    conn.close()
    return jsonify({
        "zone": zone_meta,
        "category_filter": category_filter,
        "total_employees": total_employees,
        "eligible_basic": eligible_basic,
        "eligible_advance": eligible_advance,
        "basic_certified": basic_count,
        "advance_certified": advance_count,
        "area_summary": area_summary,
        "certified_associates": certified_associates
    })

# Subordinate-Aware Employees List Endpoint
@app.route('/api/employees')
def get_employees():
    supervisor = request.args.get('supervisor') or request.args.get('current_user')
    include_self = request.args.get('include_self', 'true').lower() == 'true'
    area = request.args.get('area')
    search = request.args.get('search')
    level = request.args.get('level')
    role = request.args.get('role')
    category = request.args.get('category')
    eligible_only = request.args.get('eligible_only', 'false').lower() == 'true'

    conn = get_db()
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
        query += ' AND working_area = ?'
        params.append(area)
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

    conn.close()
    return jsonify(emps)

@app.route('/api/employees/<int:emp_id>')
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
    conn.close()
    return jsonify(emp_dict)

@app.route('/api/employees/<int:emp_id>/journey_update', methods=['POST'])
def update_journey(emp_id):
    data = request.get_json(silent=True) or {}
    field = data.get('field')
    val = data.get('value')

    allowed_fields = [
        'training_status', 'pre_test_score', 'post_test_score', 'assignment_status',
        'presentation_mgr', 'presentation_vp', 'presentation_dmd',
        'practitioner_certified', 'jishuken_1', 'jishuken_2',
        'champion_eval', 'champion_certified', 'current_level', 'target_level'
    ]
    if field not in allowed_fields:
        return jsonify({"error": "Invalid field"}), 400

    conn = get_db()
    cursor = conn.cursor()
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
    
    if not updated_emp:
        return jsonify({"error": "Employee not found"}), 404
    return jsonify(dict(updated_emp))

@app.route('/api/profile/avatar', methods=['POST', 'DELETE'])
@app.route('/api/employees/<emp_identifier>/avatar', methods=['POST', 'DELETE'])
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

@app.route('/api/employees/<int:emp_id>/evidence', methods=['GET', 'POST'])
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
                save_path = os.path.join(app.config['UPLOAD_FOLDER'], stored_filename)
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

@app.route('/api/komarigoto', methods=['GET', 'POST'])
def add_komarigoto():
    if request.method == 'GET':
        supervisor = request.args.get('supervisor') or request.args.get('emp_no')
        conn = get_db()
        cursor = conn.cursor()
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
    category = data.get('category', 'P')
    current_cond = data.get('current_condition', '')
    target_cond = data.get('target_condition', '')
    impact = data.get('impact', '')
    priority = int(data.get('priority', 1))
    viewpoints = data.get('viewpoints_21', '')
    countermeasures = data.get('countermeasures', '')
    feasibility = data.get('feasibility', 'Feasible')
    unfeasible_reason = data.get('unfeasible_reason', '')
    status = data.get('status', 'Identified')
   

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO komarigoto (
            emp_id, challenge, category, current_condition, target_condition,
            impact, priority, viewpoints_21, countermeasures, feasibility, unfeasible_reason, status
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (emp_id, challenge, category, current_cond, target_cond, impact, priority, viewpoints, countermeasures, feasibility, unfeasible_reason, status))

    cursor.execute('UPDATE employees SET assignment_status = 2 WHERE id = ? AND assignment_status < 2', (emp_id,))
    conn.commit()
    new_id = cursor.lastrowid
    conn.close()
    return jsonify({"success": True, "id": new_id})

@app.route('/api/certifications')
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

@app.route('/api/certifications/issue', methods=['POST'])
def issue_certification():
    data = request.get_json(silent=True) or {}
    emp_id = data.get('emp_id')
    category = data.get('category')
    level_name = data.get('level_name')
    signatory = data.get('signatory', 'TPS Coordinator (TIEI)')
    batch_code = data.get('batch_code')

    conn = get_db()
    ensure_app_schema(conn)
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
            'UPDATE employees SET tps_advance_certified = 1, champion_certified = 1, current_level = 3, target_level = 4, training_status = 2 WHERE id = ?',
            (emp_id,)
        )
    else:
        cursor.execute(
            'UPDATE employees SET tps_basic_certified = 1, practitioner_certified = 1, current_level = 2, target_level = 3, training_status = 2 WHERE id = ?',
            (emp_id,)
        )

    conn.commit()
    conn.close()
    return jsonify({"success": True, "cert_no": cert_no, "category": category})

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

@app.route('/api/training_batches', methods=['GET', 'POST'])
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
                f'SELECT id, emp_no, name, working_area, hierarchy_role, training_status FROM employees WHERE UPPER(emp_no) IN ({ph})',
                [str(x).strip().upper() for x in selected_emp_nos]
            ).fetchall()
        elif selected_emp_ids:
            ph = ','.join(['?'] * len(selected_emp_ids))
            trainee_rows = cursor.execute(
                f'SELECT id, emp_no, name, working_area, hierarchy_role, training_status FROM employees WHERE id IN ({ph})',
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
            ''', (batch_id, raw_code, tr['id'], tr['emp_no'], tr['name'], tr.get['hierarchy_role'], tr.get['working_area'], category, resolved_admin_name, now_iso))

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
        conn.close()
        return jsonify({
            "success": True,
            "batch": dict(created_batch),
            "enrolled_count": len(valid_trainees),
            "session_dates": session_dates,
            "message": f"Batch {raw_code} ({category}) scheduled with {len(valid_trainees)} trainees!"
        })

    # GET batches list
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

@app.route('/api/training_batches/<batch_identifier>', methods=['DELETE'])
def delete_training_batch(batch_identifier):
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
        return jsonify({"success": False, "error": "Access Denied: Only Admin can delete batches."}), 403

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

@app.route('/api/training_batches/<batch_identifier>/members', methods=['GET', 'POST'])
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
    b_id = batch['id'] if batch else batch_identifier
    b_code = batch['batch_code'] if batch else str(batch_identifier)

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

@app.route('/api/training_batches/<batch_identifier>/members/<emp_no>', methods=['DELETE'])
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

@app.route('/api/training_batches/<batch_identifier>/sessions', methods=['POST'])
def add_batch_session(batch_identifier):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()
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

    batch = _get_batch_row(cursor, batch_identifier)
    if not batch:
        conn.close()
        return jsonify({"success": False, "error": "Batch not found"}), 404

    session_date = str(data.get('session_date') or '').strip()
    start_time = str(data.get('start_time') or batch.get('start_time') or '09:00').strip()
    end_time = str(data.get('end_time') or batch.get('end_time') or '17:00').strip()
    session_topic = str(data.get('session_topic') or batch.get('module_name') or 'Training Session').strip()
    if not session_date:
        conn.close()
        return jsonify({"success": False, "error": "Session date is required"}), 400

    topic_label = f"{session_topic} ({start_time} - {end_time})"
    members = cursor.execute(
        'SELECT emp_id, emp_no, emp_name, working_area FROM batch_enrollments WHERE batch_id = ? OR batch_code = ?',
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
    conn.close()
    return jsonify({"success": True, "created_attendance_rows": created, "session_date": session_date, "session_topic": topic_label})

@app.route('/api/training_batches/<batch_identifier>/certify', methods=['POST'])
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
                'UPDATE employees SET tps_advance_certified = 1, champion_certified = 1, current_level = 3, target_level = 4, training_status = 2 WHERE id = ?',
                (eid,)
            )
        else:
            cursor.execute(
                'UPDATE employees SET tps_basic_certified = 1, practitioner_certified = 1, current_level = 2, target_level = 3, training_status = 2 WHERE id = ?',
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

@app.route('/api/kaizen_requests')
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


@app.route('/api/proposals/kaizen_analytics')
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
    dept_filter = (request.args.get('dept') or 'ALL').strip()

    is_admin = False
    viewer_dept = ''
    viewer_dept_code = ''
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
        else:
            is_admin = is_tps_admin_user(None, emp_no_arg)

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
        if dept_filter and dept_filter.upper() != 'ALL':
            scoped = [
                r for r in all_rows
                if (r.get('department_name') or r.get('line') or '').strip().upper() == dept_filter.upper()
            ]
        else:
            scoped = all_rows
    else:
        vd_up = viewer_dept.upper()
        vc_up = viewer_dept_code.upper()
        scoped = [
            r for r in all_rows
            if (vd_up and (r.get('department_name') or r.get('line') or '').strip().upper() == vd_up)
            or (vc_up and (r.get('department_no') or '').strip().upper() == vc_up)
        ]

    # 1. Monthly Trend + Per-Month Click Details
    def _month_sort_key(label):
        s = (label or '').strip()
        for fmt in ('%b %Y', '%B %Y', '%b-%Y', '%Y-%m', '%m/%Y'):
            try:
                return _dt.strptime(s, fmt)
            except ValueError:
                pass
        return _dt(9999, 12, 31)

    approved_set = set(APPROVED_KAIZEN_STATUSES)
    month_counts = {}
    month_details = {}
    for r in scoped:
        m = (r.get('month_year') or '').strip()
        if not m:
            continue
        month_counts[m] = month_counts.get(m, 0) + 1
        md = month_details.setdefault(m, {"total": 0, "approved": 0, "total_points": 0, "items": []})
        md["total"] += 1
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        if st_up in approved_set:
            md["approved"] += 1
        pts_val = int(r.get('points') or 0)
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

    # 3. Department-Wise Kaizens & Department Scores
    dept_agg = {}
    tl_agg = {}
    for r in scoped:
        dname = (r.get('department_name') or r.get('line') or 'GD').strip() or 'GD'
        st_up = (r.get('status') or 'SUBMITTED').strip().upper()
        is_app = st_up in approved_set
        pts_val = int(r.get('points') or 0)

        da = dept_agg.setdefault(dname, {"proposed": 0, "approved": 0, "points": 0})
        da["proposed"] += 1
        if is_app:
            da["approved"] += 1
        da["points"] += pts_val

        # Resolve TL for TL-wise Kaizen graph
        eno = str(r.get('emp_no') or '').strip().upper()
        emp_obj = emp_by_no.get(eno) or (emp_by_no.get(eno.zfill(5)) if eno.isdigit() else None)
        tl_name = None
        if emp_obj:
            if emp_obj.get('hierarchy_role') == 'TL':
                tl_name = emp_obj.get('name')
            else:
                boss_no = str(emp_obj.get('reports_to_emp_no') or '').strip().upper()
                boss_obj = emp_by_no.get(boss_no) or (emp_by_no.get(boss_no.zfill(5)) if boss_no.isdigit() else None)
                if boss_obj and boss_obj.get('hierarchy_role') == 'TL':
                    tl_name = boss_obj.get('name')
                elif boss_obj and boss_obj.get('name'):
                    tl_name = boss_obj.get('name')
                elif emp_obj.get('boss_name'):
                    tl_name = str(emp_obj.get('boss_name')).split('(')[0].strip()
        if tl_name:
            ta = tl_agg.setdefault(tl_name, {"proposed": 0, "approved": 0, "points": 0})
            ta["proposed"] += 1
            if is_app:
                ta["approved"] += 1
            ta["points"] += pts_val

    sorted_depts = sorted(dept_agg.items(), key=lambda kv: kv[1]["proposed"], reverse=True)[:12]
    sorted_dept_scores = sorted(dept_agg.items(), key=lambda kv: kv[1]["points"], reverse=True)[:12]
    sorted_tls = sorted(tl_agg.items(), key=lambda kv: kv[1]["proposed"], reverse=True)[:12]

    return jsonify({
        "is_admin": is_admin,
        "viewer_department": "All Departments" if is_admin and dept_filter.upper() == 'ALL' else (dept_filter if is_admin else (viewer_dept or 'My Department')),
        "departments": all_depts if is_admin else ([viewer_dept] if viewer_dept else []),
        "total_records": len(scoped),
        "monthly_trend": {
            "labels": sorted_months,
            "counts": [month_counts[m] for m in sorted_months]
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
            "approved": [v["approved"] for _, v in sorted_tls]
        },
        "dept_scores": {
            "labels": [k for k, _ in sorted_dept_scores],
            "total_points": [v["points"] for _, v in sorted_dept_scores],
            "avg_points": [round(v["points"] / v["approved"], 1) if v["approved"] > 0 else 0.0 for _, v in sorted_dept_scores]
        }
    })

# ==========================================
# TRAINING ATTENDANCE ENDPOINTS (Mark & Track)
# ==========================================
@app.route('/api/attendance', methods=['GET', 'POST'])
def manage_attendance():
    conn = get_db()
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
                existing = cursor.execute('''
                    SELECT id FROM training_attendance
                    WHERE (batch_id = ? OR batch_code = ?) AND emp_id = ? AND session_date = ?
                ''', (batch_id, str(batch_id), emp_id, session_date)).fetchone()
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
                    batch = cursor.execute('SELECT id, batch_code FROM training_batches WHERE id = ? OR batch_code = ?', (batch_id, str(batch_id))).fetchone()
                    e_no = (emp['emp_no'] if isinstance(emp, dict) else emp[0]) if emp else ''
                    e_name = (emp['name'] if isinstance(emp, dict) else emp[1]) if emp else ''
                    e_dept = (emp['working_area'] if isinstance(emp, dict) else emp[2]) if emp else 'GD'
                    b_id = (batch['id'] if isinstance(batch, dict) else batch[0]) if batch else batch_id
                    b_code = (batch['batch_code'] if isinstance(batch, dict) else batch[1]) if batch else str(batch_id)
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
        query += ' AND (batch_id = ? OR batch_code = ?)'
        params.extend([batch_id, str(batch_id)])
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

@app.route('/api/attendance/summary')
def get_attendance_summary():
    conn = get_db()
    cursor = conn.cursor()
    batch_param = request.args.get('batch_id', '')
    viewer_emp_no = request.args.get('viewer_emp_no')
    viewer_role = request.args.get('viewer_role')

    # Candidate-wise summary for batch
    rows = cursor.execute('''
        SELECT emp_id, emp_no, emp_name, department,
               COUNT(*) as total_sessions,
               SUM(CASE WHEN status = 'Present' THEN 1 ELSE 0 END) as attended_sessions,
               SUM(CASE WHEN status = 'Absent' THEN 1 ELSE 0 END) as absent_sessions
        FROM training_attendance
        WHERE batch_id = ? OR batch_code = ?
        GROUP BY emp_id, emp_no, emp_name, department
        ORDER BY emp_name ASC
    ''', (batch_param, str(batch_param))).fetchall()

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
    session_rows = cursor.execute('''
        SELECT DISTINCT session_date, session_topic 
        FROM training_attendance 
        WHERE batch_id = ? OR batch_code = ?
        ORDER BY session_date ASC
    ''', (batch_param, str(batch_param))).fetchall()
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

# ==========================================
# DEPARTMENT TPS NOMINATIONS / PROPOSALS (API-FED VIEW)
# ==========================================
@app.route('/api/department_nominations/stats')
def get_department_nominations_stats():
    conn = get_db()
    cursor = conn.cursor()

    supervisor = request.args.get('supervisor') or request.args.get('emp_no') or request.args.get('current_user')
    where_clause = ""
    params = []
    can_view_graphs = True

    if supervisor:
        sup_clean = str(supervisor).strip().upper()
        if not is_tps_admin_user(None, sup_clean):
            sup_emp = cursor.execute('SELECT hierarchy_role, hierarchy_rank FROM employees WHERE UPPER(emp_no) = ?', (sup_clean,)).fetchone()
            if sup_emp:
                role = sup_emp['hierarchy_role'] if isinstance(sup_emp, dict) else sup_emp[0]
                rank = sup_emp['hierarchy_rank'] if isinstance(sup_emp, dict) else sup_emp[1]
                if not is_tps_admin_user(role, sup_clean) and rank > 3:
                    can_view_graphs = False

                if not is_tps_admin_user(role, sup_clean):
                    sub_ids = get_subordinate_emp_nos(cursor, sup_clean)
                    if sub_ids:
                        placeholders = ','.join(['?'] * len(sub_ids))
                        where_clause = f" WHERE emp_no IN ({placeholders})"
                        params = list(sub_ids)
                    else:
                        where_clause = " WHERE 1=0"

    rows = cursor.execute(f'''
        SELECT department,
               COUNT(*) as total_proposed,
               SUM(CASE WHEN status IN ('Enrolled in Batch', 'Training Completed') THEN 1 ELSE 0 END) as enrolled,
               SUM(CASE WHEN status = 'Training Completed' THEN 1 ELSE 0 END) as completed,
               SUM(CASE WHEN status = 'Proposed' THEN 1 ELSE 0 END) as pending_review
        FROM department_nominations
        {where_clause}
        GROUP BY department
        ORDER BY total_proposed DESC
    ''', params).fetchall()

    departments = []
    proposed = []
    enrolled = []
    completed = []
    pending = []

    for r in rows:
        departments.append(r['department'])
        proposed.append(r['total_proposed'])
        enrolled.append(r['enrolled'])
        completed.append(r['completed'])
        pending.append(r['pending_review'])

    total_all_proposed = sum(proposed)
    total_all_enrolled = sum(enrolled)
    total_all_completed = sum(completed)

    conn.close()
    return jsonify({
        "can_view_graphs": can_view_graphs,
        "departments": departments,
        "proposed": proposed,
        "enrolled": enrolled,
        "completed": completed,
        "pending": pending,
        "total_proposed": total_all_proposed,
        "total_enrolled": total_all_enrolled,
        "total_completed": total_all_completed
    })

@app.route('/api/department_nominations', methods=['GET', 'POST'])
def manage_department_nominations():
    conn = get_db()
    cursor = conn.cursor()

    if request.method == 'POST':
        # API integration endpoint to ingest proposal(s) from external department system
        payload = request.get_json(silent=True) or {}
        records = payload if isinstance(payload, list) else (payload.get('proposals') or payload.get('data') or [payload])
        inserted = 0
        for data in records:
            emp_no = str(data.get('emp_no') or data.get('EMP_NO') or '').strip().upper()
            emp_name = str(data.get('emp_name') or data.get('EMP_NAME') or '').strip()
            if not emp_no and not emp_name:
                continue
            matched = cursor.execute("SELECT id, working_area, designation, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?", (emp_no,)).fetchone()
            emp_id = (matched['id'] if isinstance(matched, dict) else matched[0]) if matched else None
            department = data.get('department') or (matched['working_area'] if isinstance(matched, dict) else matched[1] if matched else 'GD')
            designation = data.get('designation') or (matched['designation'] if isinstance(matched, dict) else matched[2] if matched else '')
            h_role = (matched['hierarchy_role'] if isinstance(matched, dict) else matched[3]) if matched else ''
            default_cat = 'TPS Advance' if h_role in TPS_ADVANCE_ROLES else 'TPS Basics'
            proposed_level = data.get('proposed_level') or default_cat
            justification = data.get('justification', 'API Department Proposal')
            nominated_by = data.get('nominated_by', 'External API')
            status = data.get('status', 'Proposed')
            batch_code = data.get('batch_code', '-')

            cursor.execute('''
                INSERT INTO department_nominations (
                    emp_id, emp_no, emp_name, department, designation, proposed_level,
                    nominated_by, nomination_date, justification, status, batch_code
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (emp_id, emp_no, emp_name, department, designation, proposed_level, nominated_by, datetime.now().strftime('%Y-%m-%d'), justification, status, batch_code))
            inserted += 1
        conn.commit()
        conn.close()
        return jsonify({"success": True, "inserted": inserted})

    # GET: Query nominations (scoped to subordinates if supervisor is not Admin)
    dept = request.args.get('department')
    status = request.args.get('status')
    search = request.args.get('search')
    supervisor = request.args.get('supervisor') or request.args.get('emp_no')

    query = 'SELECT * FROM department_nominations WHERE 1=1'
    params = []

    if supervisor:
        sup_clean = str(supervisor).strip().upper()
        sup_emp = cursor.execute('SELECT emp_no, hierarchy_role FROM employees WHERE UPPER(emp_no) = ?', (sup_clean,)).fetchone()
        s_role = (sup_emp['hierarchy_role'] if isinstance(sup_emp, dict) else sup_emp[1]) if sup_emp else None
        if not is_tps_admin_user(s_role, sup_clean):
            u_emp = sup_emp['emp_no'] if isinstance(sup_emp, dict) else (sup_emp[0] if sup_emp else sup_clean)
            allowed = [u_emp] + get_subordinate_emp_nos(cursor, u_emp)
            placeholders = ','.join(['?'] * len(allowed))
            query += f' AND UPPER(emp_no) IN ({placeholders})'
            params.extend([x.upper() for x in allowed])

    if dept and dept != 'ALL':
        query += ' AND department = ?'
        params.append(dept)
    if status and status != 'ALL':
        query += ' AND status = ?'
        params.append(status)
    if search:
        query += ' AND (UPPER(emp_name) LIKE ? OR UPPER(emp_no) LIKE ? OR UPPER(justification) LIKE ?)'
        sq = f'%{search.upper()}%'
        params.extend([sq, sq, sq])

    query += ' ORDER BY id DESC'
    rows = cursor.execute(query, params).fetchall()
    nominations = [dict(r) for r in rows]
    conn.close()
    return jsonify(nominations)

@app.route('/api/promotion_readiness/<int:emp_id>')
def check_promotion_readiness(emp_id):
    import math
    conn = get_db()
    cursor = conn.cursor()
    emp = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Not found"}), 404
    emp = dict(emp)

    # Sync Kaizen metrics directly from kaizen_requests (supports APPVD & 50% of proposed rule)
    eno = str(emp.get('emp_no') or '').strip().upper()
    eno_variants = sorted({eno, eno.lstrip('0') or '0', eno.zfill(5)} if eno.isdigit() else {eno})
    ph = ','.join(['?'] * len(eno_variants))
    emp_kaizens = [
        dict(r) for r in cursor.execute(
            f"SELECT status, COALESCE(points, 0) AS points FROM kaizen_requests WHERE emp_id = ? OR UPPER(COALESCE(emp_no, '')) IN ({ph})",
            [emp_id] + eno_variants
        ).fetchall()
    ]
    if emp_kaizens:
        proposed_count = len(emp_kaizens)
        appvd_count = sum(1 for k in emp_kaizens if str(k.get('status') or '').strip().upper() in APPROVED_KAIZEN_STATUSES)
    else:
        proposed_count = int(emp.get('kaizens_submitted') or 0)
        appvd_count = int(emp.get('kaizens_approved') or 0)

    req_kaizens = math.ceil(proposed_count * 0.5) if proposed_count > 0 else 1
    met_kaizens = (proposed_count > 0 and appvd_count >= req_kaizens)
    pct_appvd = round((appvd_count / proposed_count) * 100, 1) if proposed_count > 0 else 0.0
    kaizen_gap_entry = {
        "item": "Approved Shop-Floor Kaizens (50% of Proposed)",
        "required": f">= {req_kaizens} APPVD (50% of {proposed_count})" if proposed_count > 0 else "Propose Kaizens & >= 50% APPVD",
        "actual": f"{appvd_count} / {proposed_count} APPVD ({pct_appvd}%)",
        "met": met_kaizens
    }

    target_level = emp['target_level']
    gaps = []
    eligibility = "Eligible"

    if target_level == 2: # Practitioner
        if emp['training_status'] < 2:
            gaps.append({"item": "TPS Intermediate Training", "required": "Completed (100%)", "actual": "Pending", "met": False})
        else:
            gaps.append({"item": "TPS Intermediate Training", "required": "Completed (100%)", "actual": "Completed", "met": True})

        if emp['post_test_score'] < 70:
            gaps.append({"item": "Post-Training Test Score", "required": ">= 70%", "actual": f"{emp['post_test_score']}%", "met": False})
        else:
            gaps.append({"item": "Post-Training Test Score", "required": ">= 70%", "actual": f"{emp['post_test_score']}%", "met": True})

        if emp['assignment_status'] < 2:
            gaps.append({"item": "Action Learning (KOMARIGOTO & 21 KVP)", "required": "Submitted & Verified", "actual": "Not Submitted", "met": False})
        else:
            gaps.append({"item": "Action Learning (KOMARIGOTO & 21 KVP)", "required": "Submitted & Verified", "actual": "Submitted", "met": True})

        if emp['presentation_mgr'] < 2 or emp['presentation_vp'] < 2:
            gaps.append({"item": "Board Presentation to MGR & VP", "required": "Completed", "actual": "Pending Leadership Review", "met": False})
        else:
            gaps.append({"item": "Board Presentation to MGR & VP", "required": "Completed", "actual": "Completed", "met": True})

        gaps.append(kaizen_gap_entry)

    elif target_level == 3: # Champion / Adv Practitioner
        if emp['practitioner_certified'] == 0:
            gaps.append({"item": "TPS Practitioner Certification", "required": "Certified", "actual": "Not Certified", "met": False})
        else:
            gaps.append({"item": "TPS Practitioner Certification", "required": "Certified", "actual": "Certified", "met": True})

        if emp['jishuken_1'] == 0:
            gaps.append({"item": "Jishuken-1 Participation", "required": "Completed", "actual": "Pending", "met": False})
        else:
            gaps.append({"item": "Jishuken-1 Participation", "required": "Completed", "actual": "Completed", "met": True})

        if emp['jishuken_2'] == 0:
            gaps.append({"item": "Jishuken-2 Participation", "required": "Completed", "actual": "Pending", "met": False})
        else:
            gaps.append({"item": "Jishuken-2 Participation", "required": "Completed", "actual": "Completed", "met": True})

        if emp['champion_eval'] < 80:
            gaps.append({"item": "Master Trainer Evaluation", "required": ">= 80%", "actual": f"{emp['champion_eval']}%", "met": False})
        else:
            gaps.append({"item": "Master Trainer Evaluation", "required": ">= 80%", "actual": f"{emp['champion_eval']}%", "met": True})

        gaps.append(kaizen_gap_entry)

    unmet_count = sum(1 for g in gaps if not g['met'])
    if unmet_count == 0:
        eligibility = "Eligible for Promotion / Level Upgrade"
        status_color = "emerald"
    elif unmet_count <= 2:
        eligibility = "Partially Eligible (Action Plan Required)"
        status_color = "amber"
    else:
        eligibility = "Not Eligible (Major Gaps Pending)"
        status_color = "rose"

    conn.close()
    return jsonify({
        "employee": {
            "id": emp['id'],
            "name": emp['name'],
            "emp_no": emp['emp_no'],
            "hierarchy_role": emp['hierarchy_role'],
            "current_level": emp['current_level']
        },
        "eligible_for_promotion": unmet_count == 0,
        "emp_name": emp['name'],
        "emp_no": emp['emp_no'],
        "current_level": emp['current_level'],
        "target_level": target_level,
        "eligibility_status": eligibility,
        "status_color": status_color,
        "gaps": gaps
    })

if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 8146))
    print(f"Starting Toyota Industries Engine India TPS LMS Live Application on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=False)
