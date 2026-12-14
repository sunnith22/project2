"""
TIEI Employee API Ingestion & Synchronization Engine
Integrates external TIEI HRMS / ERP Employee APIs into TPS Database.

Field Mapping:
- EMP_NO             -> employees.emp_no
- EMP_NAME           -> employees.name
- EMP_BOSS           -> employees.reports_to_emp_no
- EMP_DEPT           -> employees.dept_code
- ADD_OFFICE_MAILID  -> employees.email
- DEP_DEPTNAME       -> employees.working_area
"""

import sqlite3
import csv
import json
import os
import time
import threading
import urllib.request
import urllib.error
import ssl
from collections import defaultdict
from datetime import datetime

try:
    import config
except ImportError:
    try:
        from . import config
    except ImportError:
        import backend.config as config

def _get_table_columns(conn, table_name):
    """Cross-database helper to list existing columns for SQLite or PostgreSQL."""
    cursor = conn.cursor()
    if getattr(conn, 'is_postgres', False):
        cursor.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
            (table_name,)
        )
        return [r['column_name'] if isinstance(r, dict) else r[0] for r in cursor.fetchall()]
    cursor.execute(f"PRAGMA table_info({table_name})")
    return [row[1] if not isinstance(row, dict) else row['name'] for row in cursor.fetchall()]

def ensure_sync_columns(conn):
    """Ensure sync and TPS category certification columns exist in employees table."""
    cursor = conn.cursor()
    cols = _get_table_columns(conn, 'employees')

    if 'grade' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN grade TEXT")
    if 'email' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN email TEXT")
    if 'dept_code' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN dept_code TEXT")
    if 'last_synced_at' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN last_synced_at TEXT")
    if 'tps_basic_certified' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_basic_certified INTEGER DEFAULT 0")
    if 'tps_advance_certified' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_advance_certified INTEGER DEFAULT 0")
    if 'tps_stage' not in cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_stage INTEGER DEFAULT 0")
    conn.commit()

# ==============================================================================
# TPS ELIGIBILITY & GRADE AUTO-MAPPING RULES
# ==============================================================================
# TPS Basics Eligible:  AE1, AE2, AE3 -> AE | Z10, Z11, Z12 -> TL
# TPS Advance Eligible: Z21, Z22 -> GL | Z23 -> AM | Z31 -> DM
# Executive Oversight:  Z32..Z51 (Manager..GM) & Z52..MD/DMD -> Manager
ELIGIBLE_GRADE_MAP = {
    # TPS Basics
    'AE1': ('AE', 6, 'Assistant Engineer'),
    'AE2': ('AE', 6, 'Assistant Engineer'),
    'AE3': ('AE', 6, 'Assistant Engineer'),
    'Z10': ('TL', 5, 'Engineer / Team Leader'),
    'Z11': ('TL', 5, 'Engineer / Team Leader'),
    'Z12': ('TL', 5, 'Engineer / Team Leader'),
    # TPS Advance
    'Z21': ('GL', 4, 'Senior Engineer / Group Leader'),
    'Z22': ('GL', 4, 'Senior Engineer / Group Leader'),
    'Z23': ('AM', 3, 'Assistant Manager'),
    'Z31': ('DM', 2, 'Deputy Manager'),
    # Senior Management / GM & Above Oversight
    'Z32': ('Manager', 1, 'Manager'),
    'Z33': ('Manager', 1, 'Senior Manager'),
    'Z41': ('Manager', 1, 'Deputy General Manager'),
    'Z42': ('Manager', 1, 'Deputy General Manager'),
    'Z51': ('Manager', 1, 'General Manager'),
    'Z52': ('Manager', 1, 'Vice President'),
    'Z61': ('Manager', 1, 'Vice President'),
    'Z62': ('Manager', 1, 'Senior Vice President'),
    'MD':  ('Manager', 1, 'Managing Director'),
    'DMD': ('Manager', 1, 'Deputy Managing Director'),
}

ADMIN_EMP_NOS = {'TPS001', '25308', '25145', '25570'}
TPS_TRAINER_EMP_NOS = {'25570'}

_INELIGIBLE_DESIG_KEYWORDS = (
    'TRAINEE', 'APPRENTICE', 'APPENTICE', 'APPERENTICE',
    'OPERATOR', 'CONTRACT', 'NURSE', 'SUPPORT ENGINEER',
    'NETWORK SUPPORT', 'SECURITY WORK PERMIT', 'TRANSLATOR',
    'COMPLIANCE ASSISTANT', 'MEDICAL ASSISTANT', 'ADMIN ASSISTANT',
    'HR ASSISTANT', 'WORKMEN', 'INTERNSHIP', 'INTERSHIP'
)


def _normalize_emp_no(val):
    s = str(val or '').strip().lstrip("'").strip()
    return s


def load_grade_lookup():
    """Loads EMP_NO -> (GRADE, DESIGNATION) from backend/data/employee_grades.csv if present."""
    grades_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'employee_grades.csv')
    lookup = {}
    if not os.path.exists(grades_path):
        return lookup
    try:
        with open(grades_path, 'r', encoding='utf-8-sig', newline='') as f:
            for row in csv.DictReader(f):
                eid = _normalize_emp_no(row.get('EMP ID') or row.get('EMP_NO') or row.get('emp_no'))
                if not eid:
                    continue
                g = str(row.get('GRADE') or row.get('grade') or '').strip().upper()
                d = str(row.get('DESIGNATION') or row.get('designation') or '').strip().upper()
                lookup[eid] = (g, d)
                if eid.isdigit():
                    lookup[eid.zfill(5)] = (g, d)
                    stripped = eid.lstrip('0')
                    if stripped:
                        lookup[stripped] = (g, d)
    except Exception as e:
        print(f"[TIEI EMP SYNC WARNING] Failed to load grade lookup CSV: {e}")
    return lookup


def load_dept_code_lookup(cursor=None):
    """Loads EMP_DEPT -> Department Name from backend/data/dept_codes.json and live kaizen_requests."""
    lookup = {}
    json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'dept_codes.json')
    if os.path.exists(json_path):
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                raw_map = json.load(f)
            if isinstance(raw_map, dict):
                for k, v in raw_map.items():
                    code = str(k or '').strip().upper()
                    name = str(v or '').strip()
                    if code and name and name != 'PRODUCTION':
                        lookup[code] = name
                        if code.isdigit():
                            lookup.setdefault(code.lstrip('0') or '0', name)
                            lookup.setdefault(code.zfill(3), name)
        except Exception as e:
            print(f"[TIEI EMP SYNC WARNING] Failed to load dept_codes.json: {e}")

    if cursor is not None:
        try:
            rows = cursor.execute(
                "SELECT department_no, department_name FROM kaizen_requests "
                "WHERE department_no IS NOT NULL AND department_no != '' "
                "AND department_name IS NOT NULL AND department_name != ''"
            ).fetchall()
            for r in rows:
                d = dict(r) if isinstance(r, dict) else {'department_no': r[0], 'department_name': r[1]}
                code = str(d.get('department_no') or '').strip().upper()
                name = str(d.get('department_name') or '').strip()
                if code and name and name.upper() != 'PRODUCTION':
                    lookup[code] = name
                    if code.isdigit():
                        lookup[code.lstrip('0') or '0'] = name
                        lookup[code.zfill(3)] = name
        except Exception:
            pass
    return lookup


def load_emp_dept_lookup(cursor=None):
    """Loads EMP_NO -> Department Name from backend/data/emp_departments.json and kaizen_requests."""
    lookup = {}
    json_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data', 'emp_departments.json')
    if os.path.exists(json_path):
        try:
            with open(json_path, 'r', encoding='utf-8') as f:
                raw_map = json.load(f)
            if isinstance(raw_map, dict):
                for k, v in raw_map.items():
                    eno = _normalize_emp_no(k).upper()
                    area = str(v or '').strip()
                    if eno and area and area.upper() != 'PRODUCTION':
                        lookup[eno] = area
                        if eno.isdigit():
                            lookup.setdefault(eno.lstrip('0') or '0', area)
                            lookup.setdefault(eno.zfill(5), area)
        except Exception as e:
            print(f"[TIEI EMP SYNC WARNING] Failed to load emp_departments.json: {e}")

    if cursor is not None:
        try:
            rows = cursor.execute(
                "SELECT emp_no, department_name FROM kaizen_requests "
                "WHERE emp_no IS NOT NULL AND emp_no != '' "
                "AND department_name IS NOT NULL AND department_name != ''"
            ).fetchall()
            for r in rows:
                d = dict(r) if isinstance(r, dict) else {'emp_no': r[0], 'department_name': r[1]}
                eno = _normalize_emp_no(d.get('emp_no')).upper()
                area = str(d.get('department_name') or '').strip()
                if eno and area and area.upper() != 'PRODUCTION':
                    lookup[eno] = area
                    if eno.isdigit():
                        lookup[eno.lstrip('0') or '0'] = area
                        lookup[eno.zfill(5)] = area
        except Exception:
            pass
    return lookup


def is_tps_eligible_record(emp_no, grade="", explicit_desig=""):
    """
    Returns True only for AE & above eligible grades:
    - Admin IDs (TPS001, 25308, 25145)
    - Grades in ELIGIBLE_GRADE_MAP (AE1-AE3, Z10-Z12, Z21-Z23, Z31, Z32-Z51/MD)
    - If grade is missing from payload, falls back to designation filtering.
    """
    if str(emp_no or '').strip().upper() in ADMIN_EMP_NOS:
        return True
    g_up = str(grade or '').strip().upper()
    if g_up:
        return g_up in ELIGIBLE_GRADE_MAP

    d_up = str(explicit_desig or '').strip().upper()
    if not d_up:
        return False
    if any(k in d_up for k in _INELIGIBLE_DESIG_KEYWORDS):
        return False
    return any(k in d_up for k in (
        'ASSISTANT ENGINEER', 'ENGINEER', 'OFFICER', 'OFFICIER',
        'EXECUTIVE', 'TEAM LEADER', 'GROUP LEADER',
        'ASSISTANT MANAGER', 'DEPUTY MANAGER', 'MANAGER', 'DIRECTOR', 'VICE PRESIDENT'
    ))


def _pick_field(item, *keys):
    """Extracts first non-empty string field matching any candidate key (exact or case-insensitive)."""
    if not isinstance(item, dict):
        return ''
    for k in keys:
        if k in item:
            v = item.get(k)
            if v is not None and not isinstance(v, (dict, list, bool)):
                s = str(v).strip()
                if s and s.lower() not in ('null', 'none', '{}'):
                    return s
    lower_map = {str(k).strip().lower(): v for k, v in item.items()}
    for k in keys:
        lk = str(k).strip().lower()
        if lk in lower_map:
            v = lower_map.get(lk)
            if v is not None and not isinstance(v, (dict, list, bool)):
                s = str(v).strip()
                if s and s.lower() not in ('null', 'none', '{}'):
                    return s
    return ''


def sanitize_employee_record(item, grade_lookup=None, dept_code_lookup=None, emp_dept_lookup=None):
    """
    Validates and normalizes incoming TIEI API payload.
    Handles empty records, dict emails like {}, and formats employee IDs.
    """
    if not isinstance(item, dict):
        return None

    emp_no = _normalize_emp_no(_pick_field(item, 'EMP_NO', 'emp_no'))
    if not emp_no:
        return None  # Skip metadata or header objects lacking EMP_NO

    name = _pick_field(item, 'EMP_NAME', 'name').upper()
    if not name:
        name = f"ASSOCIATE {emp_no}"

    boss_emp_no = _normalize_emp_no(_pick_field(item, 'EMP_BOSS', 'reports_to', 'reports_to_emp_no'))
    if not boss_emp_no or boss_emp_no.lower() in ('null', 'none', '{}'):
        boss_emp_no = None
    explicit_boss_name = _pick_field(item, 'BOSS_NAME', 'boss_name').upper()

    dept_code = _pick_field(item, 'EMP_DEPT', 'dept_code') or None

    explicit_dept = _pick_field(
        item,
        'DEP_DEPTNAME', 'DEP_DEPT_NAME', 'DEPT_NAME', 'DEPARTMENT_NAME',
        'DEPARTMENT', 'DEP_NAME', 'DEPT_DESC', 'DEPARTMENT_DESC',
        'dept_name', 'working_area'
    )
    dept_name = explicit_dept
    if not dept_name and dept_code and dept_code_lookup:
        dc_up = dept_code.strip().upper()
        dept_name = (
            dept_code_lookup.get(dc_up)
            or (dept_code_lookup.get(dc_up.lstrip('0') or '0') if dc_up.isdigit() else None)
            or (dept_code_lookup.get(dc_up.zfill(3)) if dc_up.isdigit() else None)
            or ''
        )
    if not dept_name and emp_dept_lookup:
        eno_up = emp_no.strip().upper()
        dept_name = (
            emp_dept_lookup.get(eno_up)
            or (emp_dept_lookup.get(eno_up.lstrip('0') or '0') if eno_up.isdigit() else None)
            or (emp_dept_lookup.get(eno_up.zfill(5)) if eno_up.isdigit() else None)
            or ''
        )

    email = _pick_field(item, 'ADD_OFFICE_MAILID', 'email').lower()

    grade = _pick_field(item, 'GRADE', 'EMP_GRADE', 'grade').upper()
    explicit_desig = _pick_field(item, 'DESIGNATION', 'EMP_DESGN', 'EMP_DESIG', 'designation')

    if grade_lookup and (not grade or not explicit_desig):
        lu = grade_lookup.get(emp_no) or grade_lookup.get(emp_no.zfill(5) if emp_no.isdigit() else emp_no)
        if lu:
            if not grade and lu[0]:
                grade = lu[0]
            if not explicit_desig and lu[1]:
                explicit_desig = lu[1]

    return {
        "emp_no": emp_no,
        "name": name,
        "reports_to_emp_no": boss_emp_no,
        "explicit_boss_name": explicit_boss_name,
        "dept_code": dept_code,
        "working_area": dept_name,
        "explicit_dept": bool(explicit_dept),
        "email": email,
        "grade": grade,
        "explicit_desig": explicit_desig
    }

def _resolve_role_and_rank(emp_no, height, explicit_desig="", grade=""):
    """
    Maps employee hierarchy role and rank for TPS eligibility:
    - TPS Basics Eligible:  AE (AE1-AE3), TL (Z10-Z12)
    - TPS Advance Eligible: GL (Z21-Z22), AM (Z23), DM (Z31)
    - Executive / Oversight (above DM): Manager (Z32-Z51 / GM / VP / MD)
    - Admin: TPS_COORDINATOR
    """
    if emp_no in TPS_TRAINER_EMP_NOS:
        return 'TRAINER', 7, 'TPS Trainer'
    if emp_no in ADMIN_EMP_NOS:
        return 'TPS_COORDINATOR', 7, 'TPS Coordinator'

    g_up = (grade or '').upper().strip()
    if g_up in ELIGIBLE_GRADE_MAP:
        role, rank, default_desig = ELIGIBLE_GRADE_MAP[g_up]
        disp_desig = explicit_desig.strip().title() if explicit_desig and explicit_desig.strip() else default_desig
        return role, rank, disp_desig

    d_up = (explicit_desig or '').upper().strip()
    if d_up:
        if any(k in d_up for k in ('TPS COORDINATOR', 'TPS_COORDINATOR')):
            return 'TPS_COORDINATOR', 7, 'TPS Coordinator'
        if any(k in d_up for k in ('DEPUTY MANAGER',)) or d_up in ('DM', 'DY MANAGER', 'DY. MANAGER'):
            return 'DM', 2, 'Deputy Manager'
        if any(k in d_up for k in ('ASSISTANT MANAGER', 'ASST MANAGER', 'ASST. MANAGER')) or d_up == 'AM':
            return 'AM', 3, 'Assistant Manager'
        if any(k in d_up for k in ('SENIOR ENGINEER', 'SENIOR OFFICER', 'SENIOR OFFICIER', 'SENOIR ENGINEER', 'GROUP LEADER')) or d_up == 'GL':
            return 'GL', 4, explicit_desig.strip().title()
        if any(k in d_up for k in ('TEAM LEADER', 'ENGINEER', 'OFFICER', 'OFFICIER', 'EXECUTIVE')) and 'ASSISTANT ENGINEER' not in d_up:
            return 'TL', 5, explicit_desig.strip().title()
        if any(k in d_up for k in ('ASSISTANT ENGINEER', 'ASSOCIATE ENGINEER')) or d_up in ('AE', 'AE1', 'AE2', 'AE3'):
            return 'AE', 6, 'Assistant Engineer'
        if any(k in d_up for k in ('SECTION MANAGER', 'HOD', 'GENERAL MANAGER', 'DGM', 'AGM', 'DIRECTOR', 'VP', 'MANAGER')):
            return 'Manager', 1, explicit_desig.strip().title()

    # Dynamic tree height fallback (when API supplies reporting tree without grade/designation)
    if height >= 5:
        return 'Manager', 1, 'Section Manager / HOD'
    elif height == 4:
        return 'DM', 2, 'Deputy Manager'
    elif height == 3:
        return 'AM', 3, 'Assistant Manager'
    elif height == 2:
        return 'GL', 4, 'Group Leader'
    elif height == 1:
        return 'TL', 5, 'Team Leader'
    else:
        return 'AE', 6, 'Associate Engineer'

def sync_employees_data(conn, records, source_label="API", prune_ineligible=None):
    """
    Safely upserts eligible employees (AE & above) into local database:
    - Filters out operators, trainees, apprentices, contract & non-eligible grades.
    - Auto-maps GRADE (AE1-AE3, Z10-Z12 -> TPS Basics; Z21-Z23, Z31 -> TPS Advance; Z32+ -> Manager).
    - Existing records: preserves current_level, certifications, kaizens, scores.
    - New records: inserts with mapped role, level 1, password 'tiei123'.
    """
    ensure_sync_columns(conn)
    cursor = conn.cursor()

    if not isinstance(records, list):
        if isinstance(records, dict):
            lower_keys = {str(k).strip().lower(): v for k, v in records.items()}
            if isinstance(lower_keys.get('data'), list):
                records = lower_keys['data']
            elif isinstance(lower_keys.get('records'), list):
                records = lower_keys['records']
            elif isinstance(lower_keys.get('employees'), list):
                records = lower_keys['employees']
            elif isinstance(lower_keys.get('items'), list):
                records = lower_keys['items']
            elif 'emp_no' in lower_keys:
                records = [records]
            else:
                raise ValueError("Employee API response must be a JSON array or have a 'data' array")
        else:
            raise ValueError("Employee API response must be a JSON array or have a 'data' array")

    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    grade_lookup = load_grade_lookup()
    dept_code_lookup = load_dept_code_lookup(cursor)
    emp_dept_lookup = load_emp_dept_lookup(cursor)

    sanitized = []
    skipped_ineligible = 0
    boss_lookup = {}
    for r in records:
        clean = sanitize_employee_record(
            r,
            grade_lookup=grade_lookup,
            dept_code_lookup=dept_code_lookup,
            emp_dept_lookup=emp_dept_lookup
        )
        if not clean:
            continue
        if not is_tps_eligible_record(clean['emp_no'], clean.get('grade', ''), clean.get('explicit_desig', '')):
            skipped_ineligible += 1
            continue
        sanitized.append(clean)
        boss_lookup[clean['emp_no']] = clean['name']

    # Also pull existing employee names into boss_lookup
    existing_emps = cursor.execute("SELECT emp_no, name, hierarchy_role FROM employees").fetchall()
    for row in existing_emps:
        r_no = row['emp_no'] if isinstance(row, dict) else row[0]
        r_name = row['name'] if isinstance(row, dict) else row[1]
        boss_lookup[r_no] = r_name

    # Build reporting tree across all records to compute dynamic hierarchy
    boss_to_subs = defaultdict(list)
    emp_map = {}
    for s in sanitized:
        emp_map[s['emp_no']] = s
        b_no = s['reports_to_emp_no']
        if b_no and b_no != s['emp_no']:
            boss_to_subs[b_no].append(s['emp_no'])

    # Compute tree heights from bottom (leaves = 0)
    height_memo = {}
    def get_height(emp_no, memo, visited=None):
        if visited is None: visited = set()
        if emp_no in memo: return memo[emp_no]
        if emp_no in visited: return 0
        visited.add(emp_no)
        children = boss_to_subs.get(emp_no, [])
        if not children:
            memo[emp_no] = 0
            return 0
        h = 1 + max(get_height(c, memo, visited.copy()) for c in children)
        memo[emp_no] = h
        return h

    for emp_no in emp_map:
        get_height(emp_no, height_memo)

    inserted = 0
    updated = 0

    for s in sanitized:
        emp_no = s['emp_no']
        name = s['name']
        boss_no = s['reports_to_emp_no']
        working_area = s['working_area']
        dept_code = s['dept_code']
        email = s['email']

        # Determine hierarchy role, rank and designation dynamically
        h = height_memo.get(emp_no, 0)
        grade = s.get('grade', '')
        role, rank, designation = _resolve_role_and_rank(emp_no, h, s.get('explicit_desig', ''), grade=grade)

        # Determine boss name string
        boss_name = None
        if boss_no and boss_no in boss_lookup:
            boss_name = f"{boss_lookup[boss_no]} (#{boss_no})"
        elif s.get('explicit_boss_name') and boss_no:
            boss_name = f"{s['explicit_boss_name']} (#{boss_no})"
        elif s.get('explicit_boss_name'):
            boss_name = s['explicit_boss_name']
        elif boss_no:
            boss_name = f"Reporting to #{boss_no}"

        # Check if already exists in DB (checks exact, zero-stripped, and zero-padded variants)
        variants = [emp_no]
        if emp_no.isdigit():
            stripped_v = emp_no.lstrip('0')
            if stripped_v:
                variants.append(stripped_v)
            variants.append(emp_no.zfill(5))
        variants = list(set(variants))
        placeholders = ','.join(['?'] * len(variants))
        exists = cursor.execute(
            f"SELECT id, hierarchy_role, hierarchy_rank, boss_name, email FROM employees WHERE emp_no IN ({placeholders}) ORDER BY CASE WHEN emp_no = ? THEN 0 ELSE 1 END",
            variants + [emp_no]
        ).fetchone()

        if exists:
            # Safe Update: DO NOT touch TPS scores, levels, stages, or certifications!
            emp_id = exists['id'] if isinstance(exists, dict) else exists[0]
            existing_boss_name = exists['boss_name'] if isinstance(exists, dict) else exists[3]
            existing_email = exists['email'] if isinstance(exists, dict) else exists[4]

            final_boss_name = boss_name or existing_boss_name
            final_email = email or existing_email

            cursor.execute("""
                UPDATE employees SET
                    emp_no = ?,
                    name = ?,
                    working_area = COALESCE(NULLIF(?, ''), NULLIF(working_area, 'PRODUCTION'), 'PRODUCTION'),
                    dept_code = ?,
                    email = ?,
                    grade = COALESCE(NULLIF(?, ''), grade),
                    reports_to_emp_no = COALESCE(?, reports_to_emp_no),
                    boss_name = COALESCE(?, boss_name),
                    hierarchy_role = ?,
                    hierarchy_rank = ?,
                    designation = ?,
                    last_synced_at = ?
                WHERE id = ?
            """, (emp_no, name, working_area, dept_code, final_email, grade, boss_no, final_boss_name, role, rank, designation, now_iso, emp_id))
            updated += 1
        else:
            cursor.execute("""
                INSERT INTO employees (
                    emp_no, name, division, working_area, dept_code, email, grade,
                    designation, boss_name, reports_to_emp_no,
                    hierarchy_role, hierarchy_rank, gender,
                    current_level, target_level, training_status,
                    pre_test_score, post_test_score, assignment_status,
                    presentation_mgr, presentation_vp, presentation_dmd,
                    practitioner_certified, jishuken_1, jishuken_2,
                    champion_eval, champion_certified,
                    kaizens_submitted, kaizens_approved, cost_savings_inr, kpi_score,
                    password, avatar, last_synced_at
                ) VALUES (
                    ?, ?, ?, ?, ?, ?, ?,
                    ?, ?, ?,
                    ?, ?, 'Male',
                    1, 2, 0,
                    0, 0, 0,
                    0, 0, 0,
                    0, 0, 0,
                    0, 0,
                    0, 0, 0, 70.0,
                    'tiei123',
                    NULL,
                    ?
                )
            """, (
                emp_no, name, "GD", working_area or "PRODUCTION", dept_code, email, grade or None,
                designation, boss_name or "TIEI Management", boss_no,
                role, rank, now_iso
            ))
            inserted += 1

    # Commit all employee upserts BEFORE optional pruning / secondary table propagation
    # so a foreign-key constraint during pruning can never roll back DEP_DEPTNAME updates.
    conn.commit()

    # Safely keep batch_enrollments working_area aligned
    try:
        for s in sanitized:
            wa = s.get('working_area')
            if wa and wa != 'PRODUCTION':
                cursor.execute("UPDATE batch_enrollments SET working_area = ? WHERE UPPER(emp_no) = ?", (wa, s['emp_no'].upper()))
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass

    # Prune ineligible employees on full roster syncs (keeps admin accounts)
    removed = 0
    if prune_ineligible is None:
        prune_ineligible = len(records) > 50
    if prune_ineligible and sanitized:
        try:
            eligible_nos = {s['emp_no'] for s in sanitized} | ADMIN_EMP_NOS
            all_db_rows = cursor.execute("SELECT id, emp_no FROM employees").fetchall()
            to_delete = []
            for row in all_db_rows:
                r_id = row['id'] if isinstance(row, dict) else row[0]
                r_no = str(row['emp_no'] if isinstance(row, dict) else row[1]).strip()
                if r_no not in eligible_nos and (not r_no.isdigit() or r_no.zfill(5) not in eligible_nos):
                    to_delete.append((r_id,))
            if to_delete:
                cursor.executemany("DELETE FROM employees WHERE id = ?", to_delete)
                conn.commit()
                removed = len(to_delete)
        except Exception as prune_err:
            print(f"[TIEI EMP SYNC WARNING] Prune skipped (foreign key reference): {prune_err}")
            try:
                conn.rollback()
            except Exception:
                pass

    api_explicit_depts = sum(1 for s in sanitized if s.get('explicit_dept'))
    non_default_depts = sum(1 for s in sanitized if s.get('working_area') and s['working_area'] != 'PRODUCTION')
    if api_explicit_depts == 0 and records and isinstance(records[0], dict):
        print(f"[TIEI EMP SYNC NOTICE] API payload had 0 explicit DEP_DEPTNAME values (keys: {list(records[0].keys())}); resolved {non_default_depts}/{len(sanitized)} via EMP_DEPT map.")
    sample_dept = next((f"{s['emp_no']}: {s['working_area']}" for s in sanitized if s.get('working_area') and s['working_area'] != 'PRODUCTION'), 'PRODUCTION')
    return {
        "success": True,
        "source": source_label,
        "synced_at": now_iso,
        "total_received": len(records),
        "valid_processed": len(sanitized),
        "skipped_ineligible": skipped_ineligible,
        "new_inserted": inserted,
        "updated": updated,
        "removed_ineligible": removed,
        "non_default_depts": non_default_depts,
        "sample_dept": sample_dept
    }

def fetch_json_from_api(api_url, auth_header=None, custom_headers=None, timeout=None, fallback_file=None, label="TIEI API"):
    """
    Shared HTTP JSON GET client supporting Bearer tokens, custom headers, and local cache fallback.
    Returns (records, source_label).
    """
    api_url = (api_url or "").strip()
    timeout = timeout or getattr(config, 'API_TIMEOUT_SECONDS', 45)

    if not api_url:
        if fallback_file and os.path.exists(fallback_file):
            print(f"[{label}] No remote API URL specified, using local cache: {fallback_file}")
            with open(fallback_file, 'r', encoding='utf-8') as f:
                return json.load(f), f"Local Cache: {os.path.basename(fallback_file)}"
        raise ValueError(f"{label} URL is not configured.")

    headers = {
        "User-Agent": "TIEI-TPS-Backend/2.0",
        "Accept": "application/json"
    }

    if auth_header:
        token_str = str(auth_header).strip()
        if token_str:
            if not token_str.lower().startswith(('bearer ', 'basic ', 'token ')):
                headers["Authorization"] = f"Bearer {token_str}"
            else:
                headers["Authorization"] = token_str

    if custom_headers and isinstance(custom_headers, dict):
        headers.update(custom_headers)

    req = urllib.request.Request(api_url, headers=headers, method="GET")
    ctx = ssl.create_default_context()

    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as response:
            status_code = response.getcode()
            if status_code != 200:
                raise RuntimeError(f"{label} returned HTTP status {status_code}")
            raw_body = response.read().decode('utf-8')
            records = json.loads(raw_body)

            if fallback_file:
                try:
                    with open(fallback_file, 'w', encoding='utf-8') as f:
                        json.dump(records, f, indent=2)
                except Exception:
                    pass

            return records, api_url
    except urllib.error.HTTPError as e:
        error_msg = e.read().decode('utf-8', errors='ignore')
        raise RuntimeError(f"HTTP Error {e.code} connecting to {label}: {error_msg or e.reason}")
    except urllib.error.URLError as e:
        if fallback_file and os.path.exists(fallback_file):
            print(f"[{label} WARNING] Remote API unreachable ({e.reason}). Falling back to local cache: {fallback_file}")
            with open(fallback_file, 'r', encoding='utf-8') as f:
                records = json.load(f)
            return records, f"Local Fallback Cache (API offline: {e.reason})"
        raise RuntimeError(f"Connection failed to '{api_url}': {e.reason}")


def fetch_and_sync_from_api(conn, api_url=None, auth_header=None, custom_headers=None, timeout=None):
    """
    Connects to the external HTTP/HTTPS TIEI Employee Details API and updates database.
    Defaults to settings configured in backend/config.py.
    """
    resolved_url = (api_url or config.TIEI_EMP_API_URL).strip()
    resolved_auth = auth_header or config.TIEI_EMP_API_KEY
    resolved_headers = custom_headers or config.TIEI_EMP_API_HEADERS
    fallback_file = getattr(config, 'LOCAL_FALLBACK_FILE', None)

    records, source_label = fetch_json_from_api(
        resolved_url,
        auth_header=resolved_auth,
        custom_headers=resolved_headers,
        timeout=timeout,
        fallback_file=fallback_file,
        label="TIEI EMP SYNC"
    )
    return sync_employees_data(conn, records, source_label=source_label)

def resolve_unknown_employee_from_api(conn, query_identifier):
    """
    Called when an associate tries to log in with an ID/email that is not in the local database.
    Attempts to pull fresh data from the configured external API.
    """
    if not config.DYNAMIC_LOGIN_SYNC or not (config.TIEI_EMP_API_URL or getattr(config, 'LOCAL_FALLBACK_FILE', None)):
        return None

    try:
        print(f"[TIEI EMP SYNC] Attempting real-time API lookup for unknown associate: '{query_identifier}'...")
        fetch_and_sync_from_api(conn)
        
        # Check if the employee is now present in the database
        cursor = conn.cursor()
        clean_id = str(query_identifier).lstrip('#').strip()
        upper_id = clean_id.upper()
        lower_email = str(query_identifier).lower().strip()

        emp = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ?', (upper_id,)).fetchone()
        if not emp and '@' in lower_email:
            emp = cursor.execute('SELECT * FROM employees WHERE LOWER(email) = ?', (lower_email,)).fetchone()
        if not emp and clean_id.isdigit():
            padded = clean_id.zfill(5).upper()
            stripped = clean_id.lstrip('0').upper()
            emp = cursor.execute('SELECT * FROM employees WHERE UPPER(emp_no) = ? OR UPPER(emp_no) = ?', (padded, stripped)).fetchone()
        return dict(emp) if emp else None
    except Exception as e:
        print(f"[TIEI EMP SYNC WARNING] Dynamic API lookup failed: {e}")
        return None

def start_background_sync_scheduler(get_db_fn, extra_sync_fns=None):
    """
    Starts a background daemon thread that runs periodic synchronization in the background.
    """
    interval_hours = getattr(config, 'BACKGROUND_SYNC_INTERVAL_HOURS', 1)
    if interval_hours <= 0:
        return

    interval_seconds = interval_hours * 3600
    callbacks = list(extra_sync_fns or [])

    def worker():
        print(f"[TIEI EMP SYNC] Background sync scheduler active (Interval: every {interval_hours} hours).")
        while True:
            time.sleep(interval_seconds)
            try:
                if config.TIEI_EMP_API_URL:
                    conn = get_db_fn()
                    res = fetch_and_sync_from_api(conn)
                    conn.close()
                    print(f"[TIEI EMP SYNC BACKGROUND] Periodic sync complete: {res.get('valid_processed')} processed ({res.get('new_inserted')} new, {res.get('updated')} updated).")
            except Exception as e:
                print(f"[TIEI EMP SYNC BACKGROUND ERROR] Periodic sync failed: {e}")

            for fn in callbacks:
                try:
                    conn = get_db_fn()
                    fn(conn)
                    conn.close()
                except Exception as e:
                    print(f"[TIEI SYNC BACKGROUND ERROR] {getattr(fn, '__name__', 'callback')} failed: {e}")

    thread = threading.Thread(target=worker, daemon=True, name="TIEI_Employee_Sync_Worker")
    thread.start()


_SYNC_TRIGGER_LOCK = threading.Lock()
_LAST_DEBOUNCED_SYNC_AT = 0.0
_STARTUP_EMP_SYNC_EVENT = threading.Event()
_STARTUP_EMP_SYNC_EVENT.set()


def mark_startup_sync_pending():
    _STARTUP_EMP_SYNC_EVENT.clear()


def mark_startup_sync_done():
    global _LAST_DEBOUNCED_SYNC_AT
    _LAST_DEBOUNCED_SYNC_AT = time.time()
    _STARTUP_EMP_SYNC_EVENT.set()


def trigger_debounced_emp_sync(get_db_fn, cooldown_seconds=60):
    """Waits briefly if startup sync is in flight, or triggers a background employee API sync if cooldown elapsed."""
    global _LAST_DEBOUNCED_SYNC_AT
    if not _STARTUP_EMP_SYNC_EVENT.is_set():
        _STARTUP_EMP_SYNC_EVENT.wait(timeout=8)
        return False
    if not getattr(config, 'TIEI_EMP_API_URL', '').strip():
        return False

    now = time.time()
    with _SYNC_TRIGGER_LOCK:
        if now - _LAST_DEBOUNCED_SYNC_AT < cooldown_seconds:
            return False
        _LAST_DEBOUNCED_SYNC_AT = now

    def _run():
        try:
            conn = get_db_fn()
            res = fetch_and_sync_from_api(conn)
            conn.close()
            print(
                f"[TIEI EMP SYNC REFRESH] API 1 sync: {res.get('valid_processed')} records "
                f"({res.get('new_inserted')} new, {res.get('updated')} updated)."
            )
        except Exception as e:
            print(f"[TIEI EMP SYNC REFRESH WARNING] Background sync failed: {e}")

    threading.Thread(target=_run, daemon=True, name="TIEI_Debounced_Emp_Sync").start()
    return True
