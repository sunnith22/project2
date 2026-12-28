"""
Shared constants, database helper, and hierarchy utilities for TIEI TPS Portal.
"""

import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from database import get_db
from init_db import ensure_app_schema
from kaizen_sync import APPROVED_KAIZEN_STATUSES

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.abspath(os.path.join(BASE_DIR, '..', 'frontend'))
TEMPLATE_DIR = os.path.join(FRONTEND_DIR, 'templates')
STATIC_DIR = os.path.join(FRONTEND_DIR, 'static')
DB_PATH = os.path.join(BASE_DIR, 'tps_database.db')
UPLOAD_FOLDER = os.path.join(STATIC_DIR, 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
UPLOAD_AVATAR_FOLDER = os.path.join(UPLOAD_FOLDER, 'avatars')
os.makedirs(UPLOAD_AVATAR_FOLDER, exist_ok=True)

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
    return role in TPS_ADVANCE_ROLES and (int(emp.get('champion_certified') or 0) == 1 or int(emp.get('current_level') or 1) >= 3)

PLANT_MAP_ZONES = [
    {"zone_id": "TNGA_ASSY", "label": "TNGA ASSY", "sub_label": "TNGA Assy 1, 2, 3 & TNGA Line Supply"},
    {"zone_id": "GD_ASSY", "label": "GD ASSY", "sub_label": "Eng Assy 1, Eng Assy 2 & Eng Assy 3"},
    {"zone_id": "GD_MC", "label": "GD M/C", "sub_label": "Eng Production - Block, Crank & Head"},
    {"zone_id": "TOOL_MGMT", "label": "TOOL MGMNT", "sub_label": "Tool Management & Engineering"},
    {"zone_id": "OTHERS", "label": "OTHERS (GD)", "sub_label": "Mfg Excellence, Prod DC, Maint, QA, HR & Other Depts"},
    {"zone_id": "TNGA_MC", "label": "TNGA M/C", "sub_label": "TNGA Machining Block, Crank & Head"},
    {"zone_id": "WAREHOUSE", "label": "New Warehouse", "sub_label": "PC, SCM, Purchase & Logistics"},
    {"zone_id": "DOJO", "label": "Dojo", "sub_label": "FST, Dojo Training & L&D"},
    {"zone_id": "UTILITY", "label": "Utility", "sub_label": "Utility, Facility & Safety"},
    {"zone_id": "D_CENTER", "label": "D Center", "sub_label": "Information Systems & Data Center"},
]

def map_working_area_to_zone(working_area):
    up = str(working_area or '').upper().strip()
    if not up:
        return 'OTHERS'
    if 'DOJO' in up or 'LEARNING AND DEVELOPMENT' in up:
        return 'DOJO'
    if 'INFORMATION SYSTEMS' in up or 'D CENTER' in up or 'DATA CENTER' in up:
        return 'D_CENTER'
    if 'UTILITY' in up or 'INFRA' in up or 'FACILITY' in up or 'SAFETY' in up:
        return 'UTILITY'
    # TNGA ASSY: TNGA ASSY 1, TNGA ASSY 2, TNGA ASSY 3, TNGA LINE SUPPLY
    if 'TNGA' in up and any(k in up for k in ('ASSY 1', 'ASSY 2', 'ASSY 3', 'ASSY-1', 'ASSY-2', 'ASSY-3', 'TNGA - ASSEMBLY', 'TNGA ASSEMBLY', 'LINE SUPPLY')) and 'LOGISTICS' not in up and 'MAINTENANCE' not in up:
        return 'TNGA_ASSY'
    # TNGA M/C: TNGA MACHINING BLOCK, CRANK, HEAD
    if 'TNGA' in up and any(k in up for k in ('HEAD', 'CRANK', 'BLOCK', 'MACHINING')) and 'LOGISTICS' not in up and 'MAINTENANCE' not in up:
        return 'TNGA_MC'
    # GD ASSY: ENG ASSY 1, ENG ASSY 2, ENG ASSY 3 (excluding maintenance)
    if any(k in up for k in ('ENG-ASSY', 'ENG ASSY', 'GD ASSY', 'GD - ASSY')) and 'MAINTENANCE' not in up:
        return 'GD_ASSY'
    # GD M/C: ENG PRODUCTION - BLOCK, CRANK, HEAD & MACHINING
    if any(k in up for k in ('ENG-PROD', 'ENG PROD', 'ENG PRODUCTION', 'GD MACHINING')):
        return 'GD_MC'
    # Tool Management inside GD
    if 'TOOL MGMT' in up or 'TOOL MANAGEMENT' in up:
        return 'TOOL_MGMT'
    # New Warehouse: PC, SCM, Purchase & Logistics
    if any(k in up for k in ('LOGISTICS', 'SCM', 'PURCHASE', 'SERVICE PARTS', 'PC -', 'PC AND', 'WAREHOUSE', 'W/H', 'DOCK')):
        return 'WAREHOUSE'
    return 'OTHERS'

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


# Helper: Find all recursive subordinates for an employee in the plant hierarchy
def _emp_no_variants(emp_no):
    s = str(emp_no or '').strip().upper()
    if not s:
        return set()
    out = {s}
    if s.isdigit():
        out.add(s.lstrip('0') or '0')
        out.add(s.zfill(5))
    return out


def get_subordinate_emp_nos(cursor, supervisor_emp_no):
    subordinates = []
    seed = str(supervisor_emp_no or '').strip()
    if not seed:
        return subordinates
    current_layer = sorted(_emp_no_variants(seed))
    visited_vars = set(current_layer)
    seen_real = set(_emp_no_variants(seed))
    while current_layer:
        placeholders = ','.join(['?'] * len(current_layer))
        rows = cursor.execute(
            f"SELECT emp_no FROM employees WHERE UPPER(COALESCE(reports_to_emp_no, '')) IN ({placeholders})",
            current_layer
        ).fetchall()
        next_layer_set = set()
        for r in rows:
            val = r['emp_no'] if isinstance(r, dict) else r[0]
            if not val:
                continue
            val_vars = _emp_no_variants(val)
            if not (val_vars & seen_real):
                seen_real |= val_vars
                subordinates.append(val)
                for vv in val_vars:
                    if vv not in visited_vars:
                        visited_vars.add(vv)
                        next_layer_set.add(vv)
        if not next_layer_set:
            break
        current_layer = sorted(next_layer_set)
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

# Full 1-15 TPS Journey Stages (1-8 Basic Level, 9-15 Advance Level)
TPS_BASIC_STAGE_MAX = 8
TPS_TOTAL_STAGES = 15
TPS_JOURNEY_STAGES = [
    {"stage": 1,  "level": "Basic",   "title": "Training"},
    {"stage": 2,  "level": "Basic",   "title": "Study Process"},
    {"stage": 3,  "level": "Basic",   "title": "Prioritise Komarigoto"},
    {"stage": 4,  "level": "Basic",   "title": "TPS Board Preparation"},
    {"stage": 5,  "level": "Basic",   "title": "Sup / Mgr Review"},
    {"stage": 6,  "level": "Basic",   "title": "Trainer Review"},
    {"stage": 7,  "level": "Basic",   "title": "Top Management Presentation"},
    {"stage": 8,  "level": "Basic",   "title": "Certification (TPS Practitioner)"},
    {"stage": 9,  "level": "Advance", "title": "Jishuken 1"},
    {"stage": 10, "level": "Advance", "title": "Jishuken 2"},
    {"stage": 11, "level": "Advance", "title": "Jishuken Board Presentation"},
    {"stage": 12, "level": "Advance", "title": "Supervisor / Manager Presentation"},
    {"stage": 13, "level": "Advance", "title": "Trainer Review"},
    {"stage": 14, "level": "Advance", "title": "Top Management Presentation"},
    {"stage": 15, "level": "Advance", "title": "TPS Champion Certificate"},
]
TPS_STAGE_TITLE_MAP = {s["stage"]: s["title"] for s in TPS_JOURNEY_STAGES}


def get_tps_stage_label(stage_num):
    n = int(stage_num or 0)
    if n <= 0:
        return "Not Started"
    title = TPS_STAGE_TITLE_MAP.get(n)
    return f"{n}. {title}" if title else f"Stage {n}"


def compute_effective_tps_stage(emp, enroll_stage=0):
    """
    Resolves an associate's effective TPS stage (0..15):
    - Advance certified -> 15
    - Basic certified -> 8 for AE/TL, or max(db_stage, 8) for Advance roles progressing 9..14
    - Otherwise -> max of stored tps_stage (clamped 0..15), batch completion stage (>=1 when training finished), or training_status >= 2 -> 1
    """
    db_stage = max(0, min(TPS_TOTAL_STAGES, int(emp.get('tps_stage') or 0)))
    if is_emp_advance_certified(emp):
        return TPS_TOTAL_STAGES
    if is_emp_basic_certified(emp):
        if emp.get('hierarchy_role') in TPS_BASIC_ROLES:
            return TPS_BASIC_STAGE_MAX
        return max(db_stage, TPS_BASIC_STAGE_MAX)
    eff = max(db_stage, int(enroll_stage or 0))
    if eff == 0 and int(emp.get('training_status') or 0) >= 2:
        eff = 1
    return max(0, min(TPS_TOTAL_STAGES, eff))


def _parse_batch_date(raw_s):
    from datetime import datetime
    s = str(raw_s or '').strip()
    if not s:
        return None
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d', '%d-%b-%Y'):
        try:
            return datetime.strptime(s[:11].strip(), fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
        try:
            return datetime.strptime(s[:10], fmt).strftime('%Y-%m-%d')
        except ValueError:
            pass
    return None


def sync_completed_training_stages(conn):
    """
    Automatically marks Stage 1 (Training) completed in employees.tps_stage & training_status=2
    for any associate enrolled in a training batch whose scheduled training period has ended.
    Does not downgrade employees already at Stage >= 2, and leaves future batches untouched.
    """
    from datetime import datetime
    try:
        now = datetime.now()
        today_str = now.strftime('%Y-%m-%d')
        now_hhmm = now.strftime('%H:%M')
        cursor = conn.cursor()

        batches = cursor.execute(
            "SELECT id, batch_code, start_date, end_date, end_time, status FROM training_batches"
        ).fetchall()
        completed_batch_ids = []
        completed_batch_codes = []
        batches_to_mark_done = []

        for br in batches:
            b = dict(br)
            b_status = str(b.get('status') or '').strip()
            eff_end = _parse_batch_date(b.get('end_date') or b.get('start_date'))
            eff_end_time = str(b.get('end_time') or '17:00').strip()[:5]
            period_ended = False
            if b_status.lower() == 'completed':
                period_ended = True
            elif eff_end:
                if eff_end < today_str:
                    period_ended = True
                elif eff_end == today_str and now_hhmm >= eff_end_time:
                    period_ended = True

            if period_ended:
                if b.get('id') is not None:
                    completed_batch_ids.append(b['id'])
                if b.get('batch_code'):
                    completed_batch_codes.append(b['batch_code'])
                if b_status.lower() == 'scheduled' and eff_end and eff_end < today_str:
                    batches_to_mark_done.append(b['id'])

        if not completed_batch_ids and not completed_batch_codes:
            return

        changed = False
        for bid in batches_to_mark_done:
            cursor.execute("UPDATE training_batches SET status = 'Completed' WHERE id = ?", (bid,))
            changed = True

        clauses = []
        params = []
        if completed_batch_ids:
            ph_id = ','.join(['?'] * len(completed_batch_ids))
            clauses.append(f"be.batch_id IN ({ph_id})")
            params.extend(completed_batch_ids)
        if completed_batch_codes:
            ph_cd = ','.join(['?'] * len(completed_batch_codes))
            clauses.append(f"be.batch_code IN ({ph_cd})")
            params.extend(completed_batch_codes)

        where_batches = " OR ".join(clauses)
        enrolls = cursor.execute(
            f"""SELECT be.id AS be_id, be.emp_id, UPPER(COALESCE(be.emp_no, '')) AS emp_no,
                       COALESCE(be.completion_status, '') AS completion_status
                FROM batch_enrollments be
                WHERE ({where_batches})""",
            params
        ).fetchall()

        emp_ids_done = set()
        emp_nos_done = set()
        for er in enrolls:
            ed = dict(er)
            cst = ed['completion_status'].strip().lower()
            if cst in ('dropped', 'cancelled'):
                continue
            if cst in ('', 'enrolled'):
                cursor.execute(
                    "UPDATE batch_enrollments SET completion_status = 'Training Completed' WHERE id = ?",
                    (ed['be_id'],)
                )
                changed = True
            if ed.get('emp_id'):
                emp_ids_done.add(int(ed['emp_id']))
            eno = ed.get('emp_no') or ''
            if eno:
                emp_nos_done.add(eno)
                if eno.isdigit():
                    emp_nos_done.add(eno.lstrip('0') or '0')
                    emp_nos_done.add(eno.zfill(5))

        if emp_ids_done:
            id_list = list(emp_ids_done)
            ph_e = ','.join(['?'] * len(id_list))
            cursor.execute(
                f"""UPDATE employees
                    SET training_status = CASE WHEN COALESCE(training_status, 0) < 2 THEN 2 ELSE training_status END,
                        tps_stage = CASE WHEN COALESCE(tps_stage, 0) < 1 THEN 1 ELSE tps_stage END
                    WHERE id IN ({ph_e})
                      AND (COALESCE(training_status, 0) < 2 OR COALESCE(tps_stage, 0) < 1)""",
                id_list
            )
            changed = True
        if emp_nos_done:
            no_list = list(emp_nos_done)
            ph_n = ','.join(['?'] * len(no_list))
            cursor.execute(
                f"""UPDATE employees
                    SET training_status = CASE WHEN COALESCE(training_status, 0) < 2 THEN 2 ELSE training_status END,
                        tps_stage = CASE WHEN COALESCE(tps_stage, 0) < 1 THEN 1 ELSE tps_stage END
                    WHERE UPPER(emp_no) IN ({ph_n})
                      AND (COALESCE(training_status, 0) < 2 OR COALESCE(tps_stage, 0) < 1)""",
                no_list
            )
            changed = True

        if changed:
            conn.commit()
    except Exception as exc:
        print(f"[TIEI STAGE SYNC ERROR] {exc}")
        try:
            conn.rollback()
        except Exception:
            pass


BASIC_STAGE_DURATION_DAYS = {1: 0, 2: 9, 3: 61, 4: 7, 5: 7, 6: 7, 7: 7, 8: 0}
BASIC_CUMULATIVE_OFFSETS = {1: 0, 2: 9, 3: 70, 4: 77, 5: 84, 6: 84, 7: 84, 8: 84}


def parse_stage_dt(raw_s):
    """Parses date/datetime strings stored in training_batches, step_evidence, or certifications."""
    from datetime import datetime
    s = str(raw_s or '').strip()
    if not s:
        return None
    for fmt in (
        '%Y-%m-%d %H:%M:%S',
        '%Y-%m-%d %H:%M',
        '%Y-%m-%dT%H:%M:%S',
        '%Y-%m-%dT%H:%M',
        '%Y-%m-%d',
        '%d-%m-%Y %H:%M:%S',
        '%d-%m-%Y %H:%M',
        '%d-%m-%Y',
        '%d/%m/%Y %H:%M:%S',
        '%d/%m/%Y %H:%M',
        '%d/%m/%Y',
        '%Y/%m/%d',
        '%d-%b-%Y',
    ):
        try:
            return datetime.strptime(s[:19].strip(), fmt)
        except ValueError:
            pass
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y'):
        try:
            return datetime.strptime(s[:10], fmt)
        except ValueError:
            pass
    return None


def blank_deadline_info():
    """Returns empty deadline payload for non-Basic stages and the Kaizen 50% target row."""
    return {
        "original_deadline_date": None,
        "original_deadline_display": "-",
        "actual_submission_date": None,
        "actual_submission_display": "-",
        "submission_status": "",
        "deadline_date": None,
        "deadline_display": "-",
        "revised_early": False,
        "duration_note": "",
        "is_overdue": False,
        "overdue_days": 0,
        "delay_days": 0,
    }


def compute_basic_stage_deadlines(emp, eff_stage, be_rows, proofs_by_stage, cert_issue_date=None, today_dt=None):
    """
    Single source of truth for dynamic & consecutive Basic Stage (1–8) deadlines
    and automatic employee progress status ('On Track' / 'Delayed').

    Rules:
      - Stage 1 (Training): T (0d)
      - Stage 2 (Study Process): +9d (1 wk + 2d)
      - Stage 3 (Prioritise Komarigoto): +61d (3d + 2d + 1 wk + 7 wks)
      - Stage 4 (TPS Board Preparation): +7d (+1 wk)
      - Stages 5, 6, 7 together (Review & Presentation): +7d (+1 wk shared)
      - Stage 8 (Certification): +0d after Stages 5–7
      - Early submission (actual < revised): next deadline counts from actual datetime
      - On-time / Late / Pending: next deadline counts from revised deadline
      - Status: 'Delayed' if any Basic stage has delay_days > 0 or is_overdue (overdue_days > 0), else 'On Track'
    """
    from datetime import datetime, timedelta

    if today_dt is None:
        today_dt = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    basic_end_dt = None
    any_done_end_dt = None
    scheduled_basic_future_dt = None
    any_future_end_dt = None
    any_completed_batch = False

    for br in (be_rows or []):
        cat_l = str(br.get('cat') or br.get('category') or '').lower()
        is_adv = ('advance' in cat_l)
        end_dt = parse_stage_dt(br.get('end_date') or br.get('start_date'))
        cst = str(br.get('completion_status') or '').strip().lower()
        bst = str(br.get('batch_status') or '').strip().lower()
        batch_finished = (
            bst == 'completed'
            or cst in ('training completed', 'certified', 'completed')
            or (end_dt is not None and end_dt < today_dt)
        )
        if batch_finished:
            any_completed_batch = True
        if not end_dt:
            continue
        if batch_finished:
            if any_done_end_dt is None or end_dt > any_done_end_dt:
                any_done_end_dt = end_dt
            if not is_adv and (basic_end_dt is None or end_dt > basic_end_dt):
                basic_end_dt = end_dt
        else:
            if any_future_end_dt is None or end_dt > any_future_end_dt:
                any_future_end_dt = end_dt
            if not is_adv and (scheduled_basic_future_dt is None or end_dt > scheduled_basic_future_dt):
                scheduled_basic_future_dt = end_dt

    if basic_end_dt is None and any_done_end_dt is not None:
        basic_end_dt = any_done_end_dt
    scheduled_future_end_dt = scheduled_basic_future_dt or any_future_end_dt

    proofs_by_stage = proofs_by_stage or {}
    if basic_end_dt is None and proofs_by_stage.get(1):
        for pr in reversed(proofs_by_stage[1]):
            dt_ev = parse_stage_dt(pr.get('uploaded_at'))
            if dt_ev:
                basic_end_dt = dt_ev
                break

    training_completed_str = basic_end_dt.strftime('%d %b %Y') if basic_end_dt else None
    cert_issue_dt = parse_stage_dt(cert_issue_date) if cert_issue_date else None

    actual_dt_by_stage = {}
    for snum_k, p_list in proofs_by_stage.items():
        parsed_pts = []
        for pr in p_list:
            pdt = parse_stage_dt(pr.get('uploaded_at'))
            if pdt:
                parsed_pts.append(pdt)
        if parsed_pts:
            actual_dt_by_stage[int(snum_k)] = min(parsed_pts)

    if 1 not in actual_dt_by_stage and basic_end_dt is not None:
        actual_dt_by_stage[1] = basic_end_dt
    if 8 not in actual_dt_by_stage and cert_issue_dt is not None:
        actual_dt_by_stage[8] = cert_issue_dt

    orig_dt_map = {}
    rev_dt_map = {}
    sub_status_map = {}

    if basic_end_dt is not None:
        def _status_for(act_dt, rev_dt):
            if act_dt is None or rev_dt is None:
                return 'Pending'
            if act_dt < rev_dt:
                return 'Early'
            if act_dt.date() == rev_dt.date():
                return 'On Time'
            return 'Late'

        def _next_base(act_dt, rev_dt):
            if act_dt is not None and act_dt < rev_dt:
                return act_dt
            return rev_dt

        orig_dt_map[1] = basic_end_dt
        rev_dt_map[1] = basic_end_dt
        act1 = actual_dt_by_stage.get(1)
        sub_status_map[1] = _status_for(act1, rev_dt_map[1])
        base_next = _next_base(act1, rev_dt_map[1])

        for s_num in (2, 3, 4):
            dur = BASIC_STAGE_DURATION_DAYS[s_num]
            orig_dt_map[s_num] = orig_dt_map[s_num - 1] + timedelta(days=dur)
            rev_dt_map[s_num] = base_next + timedelta(days=dur)
            act_s = actual_dt_by_stage.get(s_num)
            sub_status_map[s_num] = _status_for(act_s, rev_dt_map[s_num])
            base_next = _next_base(act_s, rev_dt_map[s_num])

        grp_orig = orig_dt_map[4] + timedelta(days=7)
        grp_rev = base_next + timedelta(days=7)
        for s_num in (5, 6, 7):
            orig_dt_map[s_num] = grp_orig
            rev_dt_map[s_num] = grp_rev
            sub_status_map[s_num] = _status_for(actual_dt_by_stage.get(s_num), grp_rev)
        base_after_grp = _next_base(actual_dt_by_stage.get(7), grp_rev)

        orig_dt_map[8] = grp_orig
        rev_dt_map[8] = base_after_grp
        sub_status_map[8] = _status_for(actual_dt_by_stage.get(8), rev_dt_map[8])

    def _fmt_dt_short(dt_val, include_time=False):
        if dt_val is None:
            return None
        if include_time and (dt_val.hour or dt_val.minute):
            return dt_val.strftime('%d %b %Y %H:%M')
        return dt_val.strftime('%d %b %Y')

    deadlines_by_stage = {}
    issues = []

    for s_num in range(1, 9):
        is_met = eff_stage >= s_num
        if basic_end_dt is None:
            if scheduled_future_end_dt is not None:
                est_dt = scheduled_future_end_dt + timedelta(days=BASIC_CUMULATIVE_OFFSETS[s_num])
                est_str = f"Est: {est_dt.strftime('%d %b %Y')}"
                deadlines_by_stage[s_num] = {
                    "original_deadline_date": est_dt.strftime('%Y-%m-%d'),
                    "original_deadline_display": est_str,
                    "actual_submission_date": None,
                    "actual_submission_display": "Pending",
                    "submission_status": "Pending",
                    "deadline_date": est_dt.strftime('%Y-%m-%d'),
                    "deadline_display": est_str,
                    "revised_early": False,
                    "duration_note": "",
                    "is_overdue": False,
                    "overdue_days": 0,
                    "delay_days": 0,
                }
            else:
                fallback_txt = "Completed (No Date)" if eff_stage >= 1 else "Pending Training"
                deadlines_by_stage[s_num] = {
                    "original_deadline_date": None,
                    "original_deadline_display": fallback_txt,
                    "actual_submission_date": None,
                    "actual_submission_display": "Completed" if is_met else "Pending",
                    "submission_status": "Completed" if is_met else "Pending",
                    "deadline_date": None,
                    "deadline_display": fallback_txt,
                    "revised_early": False,
                    "duration_note": "",
                    "is_overdue": False,
                    "overdue_days": 0,
                    "delay_days": 0,
                }
            continue

        o_dt = orig_dt_map[s_num]
        r_dt = rev_dt_map[s_num]
        a_dt = actual_dt_by_stage.get(s_num)
        sub_st = sub_status_map.get(s_num, 'Pending')
        if a_dt is None and is_met:
            act_disp = "Completed"
            sub_st = "Completed"
        elif a_dt is not None:
            act_disp = _fmt_dt_short(a_dt, include_time=True)
        else:
            act_disp = "Pending"

        delay_days = (a_dt.date() - r_dt.date()).days if (a_dt is not None and a_dt.date() > r_dt.date()) else 0
        overdue_days = (today_dt.date() - r_dt.date()).days if (not is_met and today_dt.date() > r_dt.date()) else 0
        revised_early = r_dt.date() < o_dt.date()

        deadlines_by_stage[s_num] = {
            "original_deadline_date": o_dt.strftime('%Y-%m-%d'),
            "original_deadline_display": _fmt_dt_short(o_dt),
            "actual_submission_date": a_dt.strftime('%Y-%m-%d %H:%M:%S') if a_dt else None,
            "actual_submission_display": act_disp,
            "submission_status": sub_st,
            "deadline_date": r_dt.strftime('%Y-%m-%d'),
            "deadline_datetime": r_dt.strftime('%Y-%m-%d %H:%M:%S'),
            "deadline_display": _fmt_dt_short(r_dt, include_time=True),
            "revised_early": revised_early,
            "duration_note": "",
            "is_overdue": overdue_days > 0,
            "overdue_days": max(0, overdue_days),
            "delay_days": max(0, delay_days),
        }

        if overdue_days > 0:
            issues.append(f"Stage {s_num} overdue by {overdue_days}d")
        elif delay_days > 0:
            issues.append(f"Stage {s_num} submitted {delay_days}d late")

    if issues:
        progress_status = "Delayed"
        reason = "; ".join(issues[:2])
        if len(issues) > 2:
            reason += f" (+{len(issues) - 2} more)"
    else:
        progress_status = "On Track"
        if basic_end_dt is None:
            if scheduled_future_end_dt is not None:
                reason = f"Scheduled training ends {scheduled_future_end_dt.strftime('%d %b %Y')}"
            elif eff_stage >= 1:
                reason = "All completed stages on track"
            else:
                reason = "Pending training"
        elif eff_stage >= TPS_BASIC_STAGE_MAX:
            reason = "All Basic stages completed on track"
        else:
            reason = "All stages on track"

    return {
        "any_completed_batch": any_completed_batch,
        "basic_end_dt": basic_end_dt,
        "scheduled_future_end_dt": scheduled_future_end_dt,
        "training_completed_str": training_completed_str,
        "deadlines_by_stage": deadlines_by_stage,
        "progress_status": progress_status,
        "progress_status_reason": reason,
    }


