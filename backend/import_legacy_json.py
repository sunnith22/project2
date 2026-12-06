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


def _match_employee(employees, raw_name, dept_hint=''):
    """Matches a legacy name (with optional department hint) to an employee row."""

    q_tokens = _norm(raw_name)
    if not q_tokens:
        return None

    q_first = q_tokens[0]
    dept_tokens = set(_norm(dept_hint))

    scored = []

    for e in employees:
        e_tokens = _norm(e['name'])
        if not e_tokens:
            continue

        score = 0

        # Exact match
        if e_tokens == q_tokens:
            score = 100

        # Strong fuzzy match on first name
        elif (
            len(q_first) >= 4 and
            (
                q_first.startswith(e_tokens[0][:4]) or
                e_tokens[0].startswith(q_first[:4])
            )
        ):
            score = 80

        # Partial token match
        elif any(
            q_first in et or et in q_first
            for et in e_tokens
            if len(et) >= 4
        ):
            score = 70

        # General token overlap
        else:
            overlap = len(set(q_tokens) & set(e_tokens))
            if overlap:
                score = overlap * 20

        if score == 0:
            continue

        area_tokens = set(_norm(e.get('working_area') or ''))
        if dept_tokens and (dept_tokens & area_tokens):
            score += 10

        scored.append((score, e))

    if not scored:
        return None

    scored.sort(key=lambda x: x[0], reverse=True)

    if scored[0][0] < 50:
        return None

    return scored[0][1]
    

def _ensure_batch(cursor, batch_code, batch_name, category, level_name, start_date, end_date, status='Completed'):
    row = cursor.execute("SELECT id FROM training_batches WHERE batch_code = ?", (batch_code,)).fetchone()
    if row:
        return row['id'] if isinstance(row, dict) else row[0]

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

    basics_matched, basics_unmatched = 0, []
    adv_matched, adv_unmatched = 0, []

    # 1. Import TPS Basics JSON
    if basics_path and os.path.exists(basics_path):
        with open(basics_path, 'r', encoding='utf-8') as f:
            basics_data = json.load(f)

        for rec in basics_data:
            name = rec.get('name', '')
            dept = rec.get('department', '')
            stage = int(rec.get('stage') or 0)
            batch_label = (rec.get('batch') or 'Legacy Basics').strip()
            batch_date = rec.get('batchDate') or rec.get('groupDate') or '2025-01-01'
            batch_slug = re.sub(r'[^A-Za-z0-9]+', '-', batch_label).strip('-').upper()
            batch_code = f"TPS-BASIC-{batch_slug}"

            emp = _match_employee(employees, name, dept)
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
                        training_status = 2
                    WHERE id = ?
                """, (emp['id'],))
                _issue_cert(cursor, emp, 'TPS Basics', batch_code, batch_date)
            else:
                cursor.execute("""
                    UPDATE employees SET
                        training_status = CASE WHEN COALESCE(training_status, 0) < 1 THEN 1 ELSE training_status END
                    WHERE id = ?
                """, (emp['id'],))

    # 2. Import TPS Advance JSON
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

            emp = _match_employee(employees, name, dept)
            if not emp:
                adv_unmatched.append(f"{name} ({dept})")
                continue

            adv_matched += 1
            batch_id = _ensure_batch(
                cursor, batch_code, f"TPS Advance - {batch_label}",
                'TPS Advance', 'Level 3: TPS Advance', batch_dates or '2025-06-15', batch_dates or '2025-06-19'
            )
            _upsert_enrollment(cursor, batch_id, batch_code, emp, 'TPS Advance', 'Certified')
            cursor.execute("""
                UPDATE employees SET
                    tps_advance_certified = 1,
                    champion_certified = 1,
                    current_level = CASE WHEN COALESCE(current_level, 1) < 3 THEN 3 ELSE current_level END,
                    target_level = 4,
                    training_status = 2
                WHERE id = ?
            """, (emp['id'],))
            _issue_cert(cursor, emp, 'TPS Advance', batch_code, batch_dates or '2025-06-19')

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
