#!/usr/bin/env python3
"""
Legacy JSON Importer for TIEI TPS Competency Portal
Imports historical TPS Basics & TPS Advance JSON records into:
- training_batches
- batch_enrollments
- certifications
- employees (tps_basic_certified, tps_advance_certified, training_status, current_level)

Works with both PostgreSQL (production) and SQLite (local/fallback) via database.get_connection().
Usage:
    python backend/import_legacy_json.py
"""

import argparse
import json
import os
import re
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from database import get_db
from init_db import ensure_app_schema

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data')
DEFAULT_BASICS = os.path.join(DATA_DIR, 'legacy_tps_basics.json')
DEFAULT_ADVANCE = os.path.join(DATA_DIR, 'legacy_tps_advance.json')


def _norm(s):
    return re.sub(r'[^a-z0-9 ]', ' ', (s or '').lower()).split()


NAME_EMP_NO_ALIASES = {
    'nishanth': '50080',
    'akshay': '50025',
    'malappa': '25058',
    'saheb g': '50037',
    'karthik l v': '50074',
    'yashodara': '50053',
    'praveen s': '50042',
    'munirathnayya': '09269',
    'sadesh kr': '25057',
    'arihant bk': '25152',
    'kannan r': '25335',
    'kalyan': '25509',
    'dj patil': '09413',
    'taneesh': '50090',
    'husheppa': '50070',
}


def _first_match(q_first, e_first):
    if q_first == e_first:
        return True
    if (q_first + 'a' == e_first) or (e_first + 'a' == q_first):
        return True
    if len(q_first) >= 5 and e_first.startswith(q_first):
        return True
    return False


def _match_employee(employees, raw_name, dept_hint='', allowed_roles=None):
    """Matches a legacy name (with optional department & role scope) to an employee row."""
    q_tokens = _norm(raw_name)
    if not q_tokens:
        return None
    alias_emp_no = NAME_EMP_NO_ALIASES.get(' '.join(q_tokens))
    if alias_emp_no:
        alias_norm = alias_emp_no.lstrip('0') or '0'
        for e in employees:
            eno = str(e.get('emp_no') or '').strip()
            if eno == alias_emp_no or (eno.isdigit() and (eno.lstrip('0') or '0') == alias_norm):
                return e
    q_joined = ''.join(q_tokens)
    q_first = q_tokens[0]
    q_rest_joined = ''.join(q_tokens[1:])
    dept_tokens = set(_norm(dept_hint))

    def _score_pool(pool):
        scored = []
        for e in pool:
            e_tokens = _norm(e['name'])
            if not e_tokens:
                continue
            e_joined = ''.join(e_tokens)
            e_first = e_tokens[0]
            e_rest_joined = ''.join(e_tokens[1:])

            score = 0
            if e_joined == q_joined:
                score = 100
            elif e_tokens == q_tokens:
                score = 95
            elif _first_match(q_first, e_first) and q_rest_joined and e_rest_joined == q_rest_joined:
                score = 92
            elif len(q_tokens) >= 2 and _first_match(q_first, e_first) and all(
                t in e_tokens or any(et.startswith(t) for et in e_tokens[1:]) or e_rest_joined.startswith(t)
                for t in q_tokens[1:]
            ):
                score = 85
            elif len(q_tokens) == 1 and _first_match(q_first, e_first):
                score = 70
            elif len(q_tokens) == 1 and q_first in e_tokens:
                score = 55
            elif len(q_first) >= 5 and (q_first.startswith(e_first[:5]) or e_first.startswith(q_first[:5])):
                score = 50

            if score == 0:
                continue

            area_tokens = set(_norm(e.get('working_area') or ''))
            if dept_tokens and (dept_tokens & area_tokens):
                score += 10

            scored.append((score, e))
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored

    primary_pool = [e for e in employees if not allowed_roles or e.get('hierarchy_role') in allowed_roles]
    scored = _score_pool(primary_pool) if primary_pool else []
    if not scored or scored[0][0] < 50:
        scored = _score_pool(employees)

    if not scored or scored[0][0] < 50:
        return None
    return scored[0][1]
    

def _ensure_batch(cursor, batch_code, batch_name, category, level_name, start_date, end_date, status='Completed'):
    row = cursor.execute("SELECT id, created_by FROM training_batches WHERE batch_code = ?", (batch_code,)).fetchone()
    if row:
        bid = row['id'] if isinstance(row, dict) else row[0]
        c_by = row['created_by'] if isinstance(row, dict) else row[1]
        if c_by == 'LEGACY_IMPORT':
            cursor.execute(
                "UPDATE training_batches SET status = ?, start_date = ?, end_date = ? WHERE id = ?",
                (status, start_date or '2024-11-01', end_date or start_date or '2024-11-01', bid)
            )
        return bid

    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cursor.execute("""
        INSERT INTO training_batches (
            batch_code, batch_name, category, level_name,
            trainer_name, venue, start_date, end_date, start_time, end_time,
            capacity, enrolled_count, status, created_by, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '09:00', '17:00', 40, 0, ?, 'LEGACY_IMPORT', ?)
    """, (
        batch_code, batch_name, category, level_name,
        "DILIP R", "TIEI TPS Dojo",
        start_date or '2024-11-01', end_date or start_date or '2024-11-01',
        status, now_iso
    ))
    new_row = cursor.execute("SELECT id FROM training_batches WHERE batch_code = ?", (batch_code,)).fetchone()
    return new_row['id'] if isinstance(new_row, dict) else new_row[0]


def _upsert_enrollment(cursor, batch_id, batch_code, emp, category, completion_status):
    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    exists = cursor.execute(
        "SELECT id FROM batch_enrollments WHERE batch_code = ? AND emp_no = ?",
        (batch_code, emp['emp_no'])
    ).fetchone()
    if exists:
        eid = exists['id'] if isinstance(exists, dict) else exists[0]
        cursor.execute(
            "UPDATE batch_enrollments SET completion_status = ? WHERE id = ?",
            (completion_status, eid)
        )
        return False

    cursor.execute("""
        INSERT INTO batch_enrollments (
            batch_id, batch_code, emp_id, emp_no, emp_name,
            hierarchy_role, working_area, category, completion_status,
            enrolled_by, enrolled_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'LEGACY_IMPORT', ?)
    """, (
        batch_id, batch_code, emp['id'], emp['emp_no'], emp['name'],
        emp.get('hierarchy_role'), emp.get('working_area'), category,
        completion_status, now_iso
    ))
    return True


def _issue_cert(cursor, emp, category, batch_code, issue_date):
    cert_no = f"TIEI-{'BSC' if category == 'TPS Basics' else 'ADV'}-{emp['emp_no']}"
    exists = cursor.execute("SELECT id FROM certifications WHERE cert_no = ?", (cert_no,)).fetchone()
    if exists:
        return False
    level_name = 'TPS Basics (Level 2)' if category == 'TPS Basics' else 'TPS Advance (Level 3)'
    cursor.execute("""
        INSERT INTO certifications (cert_no, emp_id, emp_name, level_name, issue_date, signatory, status, batch_code)
        VALUES (?, ?, ?, ?, ?, 'DILIP R (TPS Trainer)', 'Issued', ?)
    """, (cert_no, emp['id'], emp['name'], level_name, issue_date or '2025-01-01', batch_code))
    return True


def import_legacy(basics_path=DEFAULT_BASICS, advance_path=DEFAULT_ADVANCE):
    conn = get_db()
    ensure_app_schema(conn)
    cursor = conn.cursor()

    employees = [dict(r) for r in cursor.execute("SELECT * FROM employees").fetchall()]

    # Clean previous LEGACY_IMPORT enrollments/certs before re-applying role-scoped matching
    cursor.execute("DELETE FROM batch_enrollments WHERE enrolled_by = 'LEGACY_IMPORT'")
    cursor.execute("DELETE FROM certifications WHERE signatory = 'DILIP R (TPS Trainer)'")
    cursor.execute("""
        UPDATE employees SET
            tps_basic_certified = 0,
            practitioner_certified = 0,
            tps_advance_certified = 0,
            champion_certified = 0,
            training_status = 0,
            current_level = 1,
            tps_stage = 0
        WHERE id NOT IN (SELECT emp_id FROM certifications WHERE emp_id IS NOT NULL)
    """)
    cursor.execute("""
        UPDATE employees SET
            tps_stage = 8
        WHERE COALESCE(tps_basic_certified, 0) = 1
          AND COALESCE(tps_advance_certified, 0) = 0
          AND COALESCE(tps_stage, 0) < 8
    """)
    cursor.execute("""
        UPDATE employees SET
            tps_stage = 15
        WHERE COALESCE(tps_advance_certified, 0) = 1
          AND COALESCE(tps_stage, 0) < 15
    """)

    LEGACY_BASIC_TO_NEW_STAGE = {1: 1, 2: 2, 3: 3, 4: 3, 5: 3, 6: 4, 7: 5, 8: 6, 9: 7, 10: 8}

    basics_matched, basics_unmatched = 0, []
    adv_matched, adv_unmatched = 0, []

    # 1. Import TPS Basics JSON (AE & TL roles only)
    if basics_path and os.path.exists(basics_path):
        with open(basics_path, 'r', encoding='utf-8') as f:
            raw_basics = json.load(f)
        if isinstance(raw_basics, dict):
            basics_data = raw_basics.get('Sheet1') or raw_basics.get('data') or next((v for v in raw_basics.values() if isinstance(v, list)), [])
        else:
            basics_data = raw_basics

        for rec in basics_data:
            name = rec.get('name', '')
            dept = rec.get('department', '')
            stage = int(rec.get('stage') or 0)
            batch_label = (rec.get('batch') or 'Legacy Basics').strip()
            batch_date = rec.get('batch_date') or rec.get('batchDate') or rec.get('date') or rec.get('groupDate') or '2025-01-01'
            batch_slug = re.sub(r'[^A-Za-z0-9]+', '-', batch_label).strip('-').upper()
            batch_code = f"TPS-BASIC-{batch_slug}"

            emp = _match_employee(employees, name, dept, allowed_roles=('AE', 'TL'))
            if not emp:
                basics_unmatched.append(f"{name} ({dept})")
                continue

            basics_matched += 1
            is_certified = stage >= 10
            batch_id = _ensure_batch(
                cursor, batch_code, f"TPS Basics - {batch_label}",
                'TPS Basics', 'Level 2: TPS Basics', batch_date, batch_date
            )
            _upsert_enrollment(
                cursor, batch_id, batch_code, emp, 'TPS Basics',
                'Certified' if is_certified else f'Stage {stage}'
            )

            if is_certified:
                cursor.execute("""
                    UPDATE employees SET
                        tps_basic_certified = 1,
                        practitioner_certified = 1,
                        current_level = CASE WHEN COALESCE(current_level, 1) < 2 THEN 2 ELSE current_level END,
                        target_level = CASE WHEN COALESCE(target_level, 2) < 3 THEN 3 ELSE target_level END,
                        training_status = 2,
                        tps_stage = 8
                    WHERE id = ?
                """, (emp['id'],))
                _issue_cert(cursor, emp, 'TPS Basics', batch_code, batch_date)
            else:
                stage_val = LEGACY_BASIC_TO_NEW_STAGE.get(stage, 1) if stage > 0 else 1
                cursor.execute("""
                    UPDATE employees SET
                        training_status = CASE WHEN COALESCE(training_status, 0) < 2 THEN 2 ELSE training_status END,
                        tps_stage = CASE WHEN COALESCE(tps_stage, 0) < ? THEN ? ELSE tps_stage END
                    WHERE id = ?
                """, (stage_val, stage_val, emp['id']))

    # 2. Import TPS Advance JSON
    def _resolve_adv_batch_meta(label_str, dates_str):
        up = (label_str or '').strip().upper()
        if '4' in up or 'JAN' in (dates_str or '').upper():
            return '2027-01-04', '2027-01-08', 'Scheduled'
        if '1' in up or 'JUN' in (dates_str or '').upper():
            return '2026-06-15', '2026-06-19', 'Completed'
        if '2' in up or 'JUL' in (dates_str or '').upper():
            return '2026-07-20', '2026-07-24', 'Completed'
        if '3' in up or 'SEP' in (dates_str or '').upper():
            return '2026-09-15', '2026-09-19', 'Completed'
        return dates_str or '2026-06-15', dates_str or '2026-06-19', 'Completed'

    if advance_path and os.path.exists(advance_path):
        with open(advance_path, 'r', encoding='utf-8') as f:
            adv_data = json.load(f)

        for rec in adv_data:
            name = rec.get('employee_name', '')
            dept = rec.get('department', '')
            batch_label = (rec.get('batch_no') or 'Legacy Advance').strip()
            batch_dates = (rec.get('batch_dates') or '').strip()
            batch_slug = re.sub(r'[^A-Za-z0-9]+', '-', batch_label).strip('-').upper()
            batch_code = f"TPS-ADV-{batch_slug}"

            emp = _match_employee(employees, name, dept, allowed_roles=('GL', 'AM', 'DM', 'TRAINER', 'TPS_COORDINATOR'))
            if not emp:
                adv_unmatched.append(f"{name} ({dept})")
                continue

            adv_matched += 1
            s_date, e_date, batch_status = _resolve_adv_batch_meta(batch_label, batch_dates)
            is_scheduled_only = (batch_status != 'Completed')
            batch_id = _ensure_batch(
                cursor, batch_code, f"TPS Advance - {batch_label}",
                'TPS Advance', 'Level 3: TPS Advance', s_date, e_date, status=batch_status
            )
            _upsert_enrollment(
                cursor, batch_id, batch_code, emp, 'TPS Advance',
                'Enrolled' if is_scheduled_only else 'Training Completed'
            )
            if is_scheduled_only:
                cursor.execute("""
                    UPDATE employees SET
                        tps_advance_certified = 0,
                        champion_certified = 0,
                        practitioner_certified = 0,
                        current_level = 1,
                        target_level = 3,
                        training_status = CASE WHEN COALESCE(training_status, 0) < 1 THEN 1 ELSE training_status END
                    WHERE id = ?
                """, (emp['id'],))
            else:
                raw_adv = int(rec.get('stage') or 2)
                adv_stage = LEGACY_BASIC_TO_NEW_STAGE.get(raw_adv, 1) if raw_adv > 0 else 1
                cursor.execute("""
                    UPDATE employees SET
                        tps_advance_certified = 0,
                        champion_certified = 0,
                        practitioner_certified = 0,
                        current_level = 1,
                        target_level = 3,
                        training_status = 2,
                        tps_stage = CASE WHEN COALESCE(tps_stage, 0) < ? THEN ? ELSE tps_stage END
                    WHERE id = ?
                """, (adv_stage, adv_stage, emp['id']))

    # Update enrolled_count on all batches
    batches = cursor.execute("SELECT id, batch_code FROM training_batches").fetchall()
    for b in batches:
        bid = b['id'] if isinstance(b, dict) else b[0]
        bcode = b['batch_code'] if isinstance(b, dict) else b[1]
        cnt_row = cursor.execute("SELECT COUNT(*) FROM batch_enrollments WHERE batch_code = ?",(bcode,)).fetchone()
        if not cnt_row:
            cnt = 0
        else:
            cnt = (cnt_row[0]
                   if not isinstance(cnt_row, dict)
                   else list(cnt_row.values())[0]
                   )
            cursor.execute(
                "UPDATE training_batches SET enrolled_count = ? WHERE id = ?",
                (cnt, bid)
                )

    conn.commit()
    conn.close()

    print(f"[LEGACY IMPORT] TPS Basics matched: {basics_matched}, unmatched: {len(basics_unmatched)}")
    if basics_unmatched:
        print("  Unmatched Basics:", basics_unmatched)
    print(f"[LEGACY IMPORT] TPS Advance matched: {adv_matched}, unmatched: {len(adv_unmatched)}")
    if adv_unmatched:
        print("  Unmatched Advance:", adv_unmatched)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="Import legacy TPS Basics & Advance JSON files.")
    parser.add_argument('--basics', default=DEFAULT_BASICS, help="Path to TPS Basics JSON")
    parser.add_argument('--advance', default=DEFAULT_ADVANCE, help="Path to TPS Advance JSON")
    args = parser.parse_args()
    import_legacy(args.basics, args.advance)
