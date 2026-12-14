"""
TIEI Suggestions / Kaizen API Synchronization Engine (API 2)
Integrates TIEI Suggestion & Cost-Savings API payloads into kaizen_requests
and rolls up employee Kaizen metrics (kaizens_submitted, kaizens_approved, cost_savings_inr).

Expected API Record Keys:
- MONTH_YEAR       -> kaizen_requests.month_year
- SUGGESTION_NO    -> kaizen_requests.control_no (unique key)
- SUGGESTION_NAME  -> kaizen_requests.work_name
- DEPARTMENT_NO    -> kaizen_requests.department_no
- DEPARTMENT_NAME  -> kaizen_requests.department_name / line
- CREATED_BY       -> kaizen_requests.emp_no (+ matched employees.id)
- SUGGESTION DATE  -> kaizen_requests.request_date (note space in key)
- STATUS           -> kaizen_requests.status (e.g. PAID)
- SUG_TOTAL_POINTS -> kaizen_requests.points
- COST_SAVINGS     -> kaizen_requests.total_cost (handles {} as 0.0)
- ACTIONS          -> kaizen_requests.actions (HTML stripped cleanly)
"""

import html
import re
from datetime import datetime

try:
    import config
    from init_db import ensure_app_schema
    from emp_sync import fetch_json_from_api
except ImportError:
    from . import config
    from .init_db import ensure_app_schema
    from .emp_sync import fetch_json_from_api

APPROVED_KAIZEN_STATUSES = {
    'APPVD', 'APPRVD', 'PAID', 'APPROVED', 'IMPLEMENTED', 'CLOSED', 'COMPLETED', 'ACCEPTED'
}

_TAG_RE = re.compile(r'<[^>]+>')
_WS_RE = re.compile(r'\s+')
_COST_CLEAN_RE = re.compile(r'[^\d.\-]')


def _clean_text(val):
    """Normalizes string values from ORDS/XML-to-JSON APIs; skips {} dicts and nulls."""
    if val is None or isinstance(val, (dict, list)):
        return ''
    s = str(val).strip()
    if s.lower() in ('null', 'none', '{}'):
        return ''
    s = html.unescape(s)
    s = _TAG_RE.sub(' ', s)
    s = _WS_RE.sub(' ', s).strip()
    return s


def _parse_cost(val):
    """Parses COST_SAVINGS handling {} / null / comma-formatted strings cleanly."""
    if val is None or isinstance(val, (dict, list, bool)):
        return 0.0
    if isinstance(val, (int, float)):
        return float(val)
    cleaned = _COST_CLEAN_RE.sub('', str(val).replace(',', '').strip())
    if not cleaned:
        return 0.0
    try:
        return float(cleaned)
    except ValueError:
        return 0.0


def _parse_int(val):
    if val is None or isinstance(val, (dict, list, bool)):
        return 0
    if isinstance(val, (int, float)):
        return int(round(val))
    try:
        return int(round(float(str(val).strip())))
    except ValueError:
        return 0


def _is_approved_status(status):
    return (status or '').strip().upper() in APPROVED_KAIZEN_STATUSES


def sanitize_kaizen_record(item):
    """Validates and normalizes a single suggestion/Kaizen API payload object."""
    if not isinstance(item, dict):
        return None

    control_no = _clean_text(
        item.get('SUGGESTION_NO') or item.get('CONTROL_NO') or item.get('control_no')
    ).upper()
    if not control_no:
        return None

    emp_no = _clean_text(
        item.get('CREATED_BY') or item.get('EMP_NO') or item.get('emp_no')
    ).upper()
    month_year = _clean_text(item.get('MONTH_YEAR') or item.get('month_year'))
    work_name = _clean_text(
        item.get('SUGGESTION_NAME') or item.get('WORK_NAME') or item.get('work_name')
    ) or f"Suggestion {control_no}"
    dept_no = _clean_text(item.get('DEPARTMENT_NO') or item.get('department_no'))
    dept_name = _clean_text(
        item.get('DEPARTMENT_NAME') or item.get('department_name') or item.get('line')
    )
    req_date = _clean_text(
        item.get('SUGGESTION DATE')
        or item.get('SUGGESTION_DATE')
        or item.get('request_date')
    ) or month_year
    status = _clean_text(item.get('STATUS') or item.get('status')).upper() or 'SUBMITTED'
    points = _parse_int(item.get('SUG_TOTAL_POINTS') if 'SUG_TOTAL_POINTS' in item else item.get('points'))
    cost = _parse_cost(item.get('COST_SAVINGS') if 'COST_SAVINGS' in item else item.get('total_cost'))
    actions = _clean_text(item.get('ACTIONS') or item.get('actions'))
    category = _clean_text(item.get('CATEGORY') or item.get('category')) or 'Suggestion / Kaizen'
    machine = _clean_text(item.get('MACHINE') or item.get('machine')) or (dept_no or '-')

    return {
        'control_no': control_no,
        'emp_no': emp_no,
        'month_year': month_year,
        'work_name': work_name,
        'category': category,
        'department_no': dept_no,
        'department_name': dept_name,
        'line': dept_name or dept_no or 'GD',
        'machine': machine,
        'total_cost': cost,
        'status': status,
        'request_date': req_date,
        'points': points,
        'actions': actions,
    }


def _extract_records(records):
    if isinstance(records, list):
        return records
    if isinstance(records, dict):
        for key in ('data', 'items', 'records', 'suggestions', 'rows', 'results'):
            if isinstance(records.get(key), list):
                return records[key]
        if 'SUGGESTION_NO' in records or 'control_no' in records:
            return [records]
    raise ValueError("Suggestion/Kaizen API response must be a JSON array or object wrapping 'data'/'items'.")


def _build_emp_lookup(cursor):
    """Maps normalized emp_no variants -> employee metadata for instant in-memory matching."""
    lookup = {}
    rows = cursor.execute("SELECT id, emp_no, name, working_area FROM employees").fetchall()
    for row in rows:
        d = dict(row)
        eno = str(d['emp_no'] or '').strip().upper()
        if not eno:
            continue
        info = (d['id'], d['emp_no'], d['name'], d.get('working_area') or 'GD')
        lookup[eno] = info
        if eno.isdigit():
            stripped = eno.lstrip('0') or '0'
            lookup.setdefault(stripped, info)
            lookup.setdefault(eno.zfill(5), info)
    return lookup


def recalculate_employee_kaizen_metrics(conn):
    """Recomputes kaizens_submitted, kaizens_approved, and cost_savings_inr from kaizen_requests."""
    cursor = conn.cursor()
    agg = {}
    rows = cursor.execute(
        "SELECT emp_id, status, COALESCE(total_cost, 0) AS total_cost FROM kaizen_requests WHERE emp_id IS NOT NULL"
    ).fetchall()
    for r in rows:
        d = dict(r)
        eid = d['emp_id']
        if eid not in agg:
            agg[eid] = [0, 0, 0.0]
        agg[eid][0] += 1
        if _is_approved_status(d.get('status')):
            agg[eid][1] += 1
        agg[eid][2] += float(d.get('total_cost') or 0.0)

    cursor.execute("UPDATE employees SET kaizens_submitted = 0, kaizens_approved = 0, cost_savings_inr = 0")
    for eid, (sub_c, app_c, sav) in agg.items():
        cursor.execute(
            "UPDATE employees SET kaizens_submitted = ?, kaizens_approved = ?, cost_savings_inr = ? WHERE id = ?",
            (sub_c, app_c, round(sav, 2), eid)
        )

    # Auto-complete Komarigoto problems whose linked Kaizen control_no is now Approved
    appvd_ctrls = {
        str(dict(r).get('control_no') or '').strip().upper()
        for r in cursor.execute("SELECT control_no, status FROM kaizen_requests").fetchall()
        if _is_approved_status(dict(r).get('status'))
    }
    if appvd_ctrls:
        kom_rows = cursor.execute(
            "SELECT id, kaizen_control_no, status FROM komarigoto WHERE kaizen_control_no IS NOT NULL AND kaizen_control_no != ''"
        ).fetchall()
        for kr in kom_rows:
            kd = dict(kr)
            k_ctrl = str(kd.get('kaizen_control_no') or '').strip().upper()
            if k_ctrl in appvd_ctrls and str(kd.get('status') or '') != 'Completed':
                cursor.execute("UPDATE komarigoto SET status = 'Completed' WHERE id = ?", (kd['id'],))

    # Backfill employees whose working_area is still empty/PRODUCTION from kaizen_requests dept_no -> dept_name
    try:
        dept_rows = cursor.execute(
            "SELECT department_no, department_name FROM kaizen_requests "
            "WHERE department_no IS NOT NULL AND department_no != '' "
            "AND department_name IS NOT NULL AND department_name != ''"
        ).fetchall()
        kzn_dept_map = {}
        for dr in dept_rows:
            dd = dict(dr)
            dc = str(dd.get('department_no') or '').strip().upper()
            dn = str(dd.get('department_name') or '').strip()
            if dc and dn and dn.upper() != 'PRODUCTION':
                kzn_dept_map[dc] = dn
                if dc.isdigit():
                    kzn_dept_map[dc.lstrip('0') or '0'] = dn
                    kzn_dept_map[dc.zfill(3)] = dn
        if kzn_dept_map:
            missing_emps = cursor.execute(
                "SELECT id, dept_code FROM employees WHERE (working_area IS NULL OR working_area = '' OR working_area = 'PRODUCTION') AND dept_code IS NOT NULL AND dept_code != ''"
            ).fetchall()
            for er in missing_emps:
                ed = dict(er)
                dc = str(ed.get('dept_code') or '').strip().upper()
                dn = kzn_dept_map.get(dc) or (kzn_dept_map.get(dc.lstrip('0') or '0') if dc.isdigit() else None)
                if dn:
                    cursor.execute("UPDATE employees SET working_area = ? WHERE id = ?", (dn, ed['id']))
    except Exception:
        pass


def sync_kaizens_data(conn, records, source_label="API"):
    """
    Upserts suggestion/Kaizen API records into kaizen_requests and updates employee rollups.
    Designed to handle large (multi-MB) payloads in a single indexed transaction.
    """
    ensure_app_schema(conn)
    cursor = conn.cursor()
    raw_list = _extract_records(records)
    now_iso = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    emp_lookup = _build_emp_lookup(cursor)
    existing_rows = cursor.execute("SELECT id, control_no FROM kaizen_requests").fetchall()
    existing_by_ctrl = {
        str(dict(r)['control_no']).upper(): dict(r)['id']
        for r in existing_rows
        if dict(r).get('control_no')
    }

    inserted = 0
    updated = 0
    matched_employees = 0
    processed = 0

    for item in raw_list:
        rec = sanitize_kaizen_record(item)
        if not rec:
            continue
        processed += 1

        eno_key = rec['emp_no']
        emp_match = emp_lookup.get(eno_key)
        if not emp_match and eno_key.isdigit():
            emp_match = emp_lookup.get(eno_key.lstrip('0') or '0') or emp_lookup.get(eno_key.zfill(5))

        if emp_match:
            emp_id, canonical_emp_no, emp_name, emp_area = emp_match
            matched_employees += 1
            line_val = rec['department_name'] or emp_area or rec['line']
        else:
            emp_id = None
            canonical_emp_no = rec['emp_no']
            emp_name = f"Associate #{rec['emp_no']}" if rec['emp_no'] else "Unknown"
            line_val = rec['department_name'] or rec['line']

        ctrl = rec['control_no']
        if ctrl in existing_by_ctrl:
            cursor.execute("""
                UPDATE kaizen_requests SET
                    emp_id = ?,
                    emp_no = ?,
                    emp_name = ?,
                    work_name = ?,
                    category = ?,
                    line = ?,
                    machine = ?,
                    total_cost = ?,
                    status = ?,
                    request_date = ?,
                    month_year = ?,
                    department_no = ?,
                    department_name = ?,
                    points = ?,
                    actions = ?,
                    synced_at = ?
                WHERE id = ?
            """, (
                emp_id, canonical_emp_no, emp_name, rec['work_name'], rec['category'],
                line_val, rec['machine'], rec['total_cost'], rec['status'], rec['request_date'],
                rec['month_year'], rec['department_no'], rec['department_name'],
                rec['points'], rec['actions'], now_iso, existing_by_ctrl[ctrl]
            ))
            updated += 1
        else:
            cursor.execute("""
                INSERT INTO kaizen_requests (
                    control_no, emp_id, emp_no, emp_name, work_name, category,
                    line, machine, total_cost, status, request_date,
                    month_year, department_no, department_name, points, actions, synced_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                ctrl, emp_id, canonical_emp_no, emp_name, rec['work_name'], rec['category'],
                line_val, rec['machine'], rec['total_cost'], rec['status'], rec['request_date'],
                rec['month_year'], rec['department_no'], rec['department_name'],
                rec['points'], rec['actions'], now_iso
            ))
            existing_by_ctrl[ctrl] = -1
            inserted += 1

    recalculate_employee_kaizen_metrics(conn)
    conn.commit()
    return {
        "success": True,
        "source": source_label,
        "synced_at": now_iso,
        "total_received": len(raw_list),
        "valid_processed": processed,
        "new_inserted": inserted,
        "updated": updated,
        "matched_employees": matched_employees
    }


def fetch_and_sync_kaizens_from_api(conn, api_url=None, auth_header=None, custom_headers=None, timeout=None):
    """Connects to TIEI Suggestion / Kaizen API (API 2) with Bearer token and syncs records."""
    resolved_url = (api_url or getattr(config, 'TIEI_KAIZEN_API_URL', '')).strip()
    resolved_auth = auth_header or getattr(config, 'TIEI_KAIZEN_API_KEY', '')
    resolved_headers = custom_headers or getattr(config, 'TIEI_KAIZEN_API_HEADERS', {})
    fallback_file = getattr(config, 'KAIZEN_LOCAL_FALLBACK_FILE', None)

    records, source_label = fetch_json_from_api(
        resolved_url,
        auth_header=resolved_auth,
        custom_headers=resolved_headers,
        timeout=timeout,
        fallback_file=fallback_file,
        label="TIEI KAIZEN SYNC"
    )
    return sync_kaizens_data(conn, records, source_label=source_label)
