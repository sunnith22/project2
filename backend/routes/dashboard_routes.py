import os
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
    BASE_DIR, UPLOAD_FOLDER, UPLOAD_AVATAR_FOLDER, get_db,
    TPS_BASIC_ROLES, TPS_ADVANCE_ROLES, TPS_ELIGIBLE_ROLES,
    ADMIN_ROLES, ADMIN_EMP_NOS, is_tps_admin_user,
    is_emp_basic_certified, is_emp_advance_certified,
    TPS_JOURNEY_STAGES, TPS_BASIC_STAGE_MAX, TPS_TOTAL_STAGES,
    get_tps_stage_label, compute_effective_tps_stage, sync_completed_training_stages,
    PLANT_MAP_ZONES, map_working_area_to_zone,
    DEPT_GROUPS, map_working_area_to_dept_group,
    get_subordinate_emp_nos, KVP_MASTER, HIERARCHY_CONFIG
)

dashboard_bp = Blueprint('dashboard_bp', __name__)


def _get_completed_training_emp_nos(cursor):
    """Returns sets of uppercase emp_nos who completed TPS Basics or TPS Advance training."""
    completed_basic_nos = set()
    completed_adv_nos = set()
    try:
        be_rows = cursor.execute("""
            SELECT be.emp_no, be.category,
                   COALESCE(be.completion_status, '') AS completion_status,
                   COALESCE(tb.status, '') AS batch_status
            FROM batch_enrollments be
            LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)
        """).fetchall()
        for br in be_rows:
            bd = dict(br)
            b_eno = str(bd.get('emp_no') or '').strip().upper()
            b_cat = str(bd.get('category') or '').strip()
            comp_st = str(bd.get('completion_status') or '').strip().lower()
            b_st = str(bd.get('batch_status') or '').strip().lower()
            if not b_eno:
                continue
            is_done = (
                comp_st in ('training completed', 'certified', 'completed')
                or comp_st.startswith('stage ')
                or (b_st == 'completed' and comp_st not in ('dropped', 'cancelled'))
            )
            if not is_done:
                continue
            if b_cat == 'TPS Advance':
                completed_adv_nos.add(b_eno)
            else:
                completed_basic_nos.add(b_eno)
    except Exception:
        pass
    return completed_basic_nos, completed_adv_nos

@dashboard_bp.route('/api/stats')
def get_stats():
    trigger_debounced_emp_sync(get_db)
    supervisor = request.args.get('supervisor') or request.args.get('current_user') or request.args.get('emp_no')
    dept_filter = (request.args.get('department') or request.args.get('dept') or '').strip()
    dept_filter_up = dept_filter.upper() if dept_filter and dept_filter.upper() != 'ALL' else ''
    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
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
    all_scoped_emps = [dict(r) for r in scoped_rows]
    available_departments = sorted({
        (e.get('working_area') or '').strip()
        for e in all_scoped_emps
        if e.get('hierarchy_role') in TPS_ELIGIBLE_ROLES and (e.get('working_area') or '').strip()
    })
    if dept_filter_up:
        scoped_emps = [
            e for e in all_scoped_emps
            if (e.get('working_area') or '').strip().upper() == dept_filter_up
        ]
    else:
        scoped_emps = all_scoped_emps
    # Only AE through DM (AE1-AE3, Z10-Z12, Z21-Z23, Z31) are participants in the TPS program;
    # roles above DM (Manager/GM/VP/MD) monitor performance and are excluded from program counts.
    program_emps = [e for e in scoped_emps if e.get('hierarchy_role') in TPS_ELIGIBLE_ROLES]

    # Identify associates who completed training in completed batches (excludes scheduled-only batches like Jan 2027 Batch 4)
    completed_basic_nos, completed_adv_nos = _get_completed_training_emp_nos(cursor)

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
        is_c = is_emp_basic_certified(e)
        eno_u = str(e.get('emp_no') or '').strip().upper()
        if is_c or (e.get('training_status') or 0) >= 2 or eno_u in completed_basic_nos:
            b["training_completed"] += 1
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
        is_c = is_emp_advance_certified(e)
        eno_u = str(e.get('emp_no') or '').strip().upper()
        if is_c or (e.get('training_status') or 0) >= 2 or eno_u in completed_adv_nos:
            a["training_completed"] += 1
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
            "basic_trained": 0,
            "advance_trained": 0,
            "departments": set()
        } for z in PLANT_MAP_ZONES
    }
    for e in program_emps:
        zid = map_working_area_to_zone(e.get('working_area'))
        zdata = zone_agg[zid]
        zdata["total_employees"] += 1
        zdata["departments"].add(e.get('working_area') or 'GD')
        eno_u = str(e.get('emp_no') or '').strip().upper()
        is_b = is_emp_basic_certified(e)
        is_a = is_emp_advance_certified(e)
        ts_num = int(e.get('training_status') or 0)
        is_b_tr = is_b or (e.get('hierarchy_role') in TPS_BASIC_ROLES and (ts_num >= 2 or eno_u in completed_basic_nos))
        is_a_tr = is_a or (e.get('hierarchy_role') in TPS_ADVANCE_ROLES and (ts_num >= 2 or eno_u in completed_adv_nos))

        if e.get('hierarchy_role') in TPS_BASIC_ROLES:
            zdata["eligible_basic"] += 1
        if e.get('hierarchy_role') in TPS_ADVANCE_ROLES:
            zdata["eligible_advance"] += 1
        if is_b:
            zdata["basic_certified"] += 1
        if is_a:
            zdata["advance_certified"] += 1
        if is_b_tr:
            zdata["basic_trained"] += 1
        if is_a_tr:
            zdata["advance_trained"] += 1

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
            "basic_trained": zd["basic_trained"],
            "advance_trained": zd["advance_trained"],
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
    if dept_filter_up:
        cert_sql += " AND UPPER(COALESCE(e.working_area, '')) = ?"
        cert_params.append(dept_filter_up)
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

    # Certified associates also completed training first, so Training Completed includes Certified
    basic_training_completed = sum(
        1 for e in basic_pool
        if is_emp_basic_certified(e)
        or (e.get('training_status') or 0) >= 2
        or str(e.get('emp_no') or '').strip().upper() in completed_basic_nos
    )
    basic_training_pct = round((basic_training_completed / len(basic_pool) * 100), 1) if basic_pool else 0.0

    advance_training_completed = sum(
        1 for e in advance_pool
        if is_emp_advance_certified(e)
        or (e.get('training_status') or 0) >= 2
        or str(e.get('emp_no') or '').strip().upper() in completed_adv_nos
    )
    advance_training_pct = round((advance_training_completed / len(advance_pool) * 100), 1) if advance_pool else 0.0

    tps_basic_stats = {
        "total_eligible": len(basic_pool),
        "certified": basic_certified_count,
        "training_completed": basic_training_completed,
        "training_pct": basic_training_pct,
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
        "training_completed": advance_training_completed,
        "training_pct": advance_training_pct,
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
        "month_stats": month_stats,
        "available_departments": available_departments,
        "selected_department": dept_filter or "ALL"
    })

@dashboard_bp.route('/api/plant_map/zone/<zone_id>')
def get_plant_map_zone_drilldown(zone_id):
    """
    Drill-through endpoint for any Plant Layout Map zone.
    Returns certified associates (green TPS Basic & orange TPS Advance),
    per-department breakdown, and eligible headcount scoped to viewer role.
    """
    zone_key = str(zone_id or '').upper()
    category_filter = str(request.args.get('category', 'all')).lower()
    map_mode = str(request.args.get('mode', 'certified')).strip().lower()
    if map_mode not in ('certified', 'trained'):
        map_mode = 'certified'
    supervisor = request.args.get('supervisor') or request.args.get('emp_no')
    dept_filter = (request.args.get('department') or request.args.get('dept') or '').strip()
    dept_filter_up = dept_filter.upper() if dept_filter and dept_filter.upper() != 'ALL' else ''

    zone_meta = next((z for z in PLANT_MAP_ZONES if z['zone_id'] == zone_key), None)
    if not zone_meta:
        return jsonify({"error": f"Unknown map zone '{zone_id}'"}), 404

    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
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
                   current_level, training_status, practitioner_certified, champion_certified,
                   COALESCE(tps_basic_certified, 0) as tps_basic_certified,
                   COALESCE(tps_advance_certified, 0) as tps_advance_certified
            FROM employees{scope_where}
            ORDER BY hierarchy_rank ASC, name ASC""",
        params
    ).fetchall()

    completed_basic_nos, completed_adv_nos = _get_completed_training_emp_nos(cursor)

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
    basic_trained_count = 0
    advance_trained_count = 0

    for r in rows:
        e = dict(r)
        if e.get('hierarchy_role') not in TPS_ELIGIBLE_ROLES:
            continue
        if dept_filter_up and (e.get('working_area') or '').strip().upper() != dept_filter_up:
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
                "advance_certified": 0,
                "basic_trained": 0,
                "advance_trained": 0
            }
        area_map[wa]["total"] += 1

        if e.get('hierarchy_role') in TPS_BASIC_ROLES:
            eligible_basic += 1
            area_map[wa]["eligible_basic"] += 1
        if e.get('hierarchy_role') in TPS_ADVANCE_ROLES:
            eligible_advance += 1
            area_map[wa]["eligible_advance"] += 1

        eno_u = str(e.get('emp_no') or '').strip().upper()
        ts_num = int(e.get('training_status') or 0)
        is_b = is_emp_basic_certified(e)
        is_a = is_emp_advance_certified(e)
        is_b_tr = is_b or (e.get('hierarchy_role') in TPS_BASIC_ROLES and (ts_num >= 2 or eno_u in completed_basic_nos))
        is_a_tr = is_a or (e.get('hierarchy_role') in TPS_ADVANCE_ROLES and (ts_num >= 2 or eno_u in completed_adv_nos))

        if is_b:
            basic_count += 1
            area_map[wa]["basic_certified"] += 1
        if is_a:
            advance_count += 1
            area_map[wa]["advance_certified"] += 1
        if is_b_tr:
            basic_trained_count += 1
            area_map[wa]["basic_trained"] += 1
        if is_a_tr:
            advance_trained_count += 1
            area_map[wa]["advance_trained"] += 1

        match_b = is_b_tr if map_mode == 'trained' else is_b
        match_a = is_a_tr if map_mode == 'trained' else is_a

        include = False
        tps_cat = None
        if category_filter == 'roster':
            include = True
            tps_cat = 'TPS Advance' if e.get('hierarchy_role') in TPS_ADVANCE_ROLES else 'TPS Basics'
        elif category_filter == 'basic' and match_b:
            include = True
            tps_cat = 'TPS Basics'
        elif category_filter == 'advance' and match_a:
            include = True
            tps_cat = 'TPS Advance'
        elif category_filter == 'all' and (match_b or match_a):
            include = True
            tps_cat = 'TPS Advance' if match_a else 'TPS Basics'

        if include:
            cinfo = cert_by_emp.get(e['id'], {})
            if is_b or is_a:
                default_status = 'Certified'
            elif is_b_tr or is_a_tr:
                default_status = 'Training Completed'
            elif ts_num >= 1:
                default_status = 'In Training'
            else:
                default_status = 'Pending'
            certified_associates.append({
                "id": e['id'],
                "emp_no": e['emp_no'],
                "name": e['name'],
                "hierarchy_role": e['hierarchy_role'],
                "designation": e['designation'],
                "working_area": wa,
                "boss_name": e.get('boss_name') or '-',
                "tps_category": tps_cat,
                "cert_no": cinfo.get('cert_no') or (f"TIEI/TPS/{e['emp_no']}" if (is_b or is_a) else default_status),
                "issue_date": cinfo.get('issue_date') or '-',
                "batch_code": cinfo.get('batch_code') or '-'
            })

    sort_key = (
        (lambda x: (x['basic_trained'] + x['advance_trained'], x['total']))
        if map_mode == 'trained'
        else (lambda x: (x['basic_certified'] + x['advance_certified'], x['total']))
    )
    area_summary = sorted(area_map.values(), key=sort_key, reverse=True)
    conn.close()
    return jsonify({
        "zone": zone_meta,
        "mode": map_mode,
        "category_filter": category_filter,
        "total_employees": total_employees,
        "eligible_basic": eligible_basic,
        "eligible_advance": eligible_advance,
        "basic_certified": basic_count,
        "advance_certified": advance_count,
        "basic_trained": basic_trained_count,
        "advance_trained": advance_trained_count,
        "area_summary": area_summary,
        "certified_associates": certified_associates
    })

# Subordinate-Aware Employees List Endpoint

@dashboard_bp.route('/api/department_nominations/stats')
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

@dashboard_bp.route('/api/department_nominations', methods=['GET', 'POST'])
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

@dashboard_bp.route('/api/promotion_readiness/<int:emp_id>')
def check_promotion_readiness(emp_id):
    import math
    from datetime import datetime, timedelta
    conn = get_db()
    ensure_app_schema(conn)
    sync_completed_training_stages(conn)
    cursor = conn.cursor()
    emp = cursor.execute('SELECT * FROM employees WHERE id = ?', (emp_id,)).fetchone()
    if not emp:
        conn.close()
        return jsonify({"error": "Not found"}), 404
    emp = dict(emp)

    def _parse_dt(raw_s):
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

    # Effective TPS Journey Stage (1-8 Basic, 9-15 Advance) + uploaded PDF proofs
    ev_rows = cursor.execute(
        'SELECT id, step_num, step_title, filename, file_url, file_size, uploaded_at, remarks FROM step_evidence WHERE emp_id = ? ORDER BY id DESC',
        (emp_id,)
    ).fetchall()
    proofs_by_stage = {}
    for evr in ev_rows:
        evd = dict(evr)
        proofs_by_stage.setdefault(int(evd.get('step_num') or 0), []).append(evd)

    # Resolve TPS Basics Training completion date from batch_enrollments / training_batches
    eno_raw = str(emp.get('emp_no') or '').strip().upper()
    eno_vars = sorted({eno_raw, eno_raw.lstrip('0') or '0', eno_raw.zfill(5)} if eno_raw.isdigit() else {eno_raw})
    eno_ph = ','.join(['?'] * len(eno_vars))
    be_rows = [
        dict(r) for r in cursor.execute(
            f"""SELECT be.completion_status, COALESCE(be.category, tb.category, '') AS cat,
                       tb.start_date, tb.end_date, COALESCE(tb.status, '') AS batch_status
                FROM batch_enrollments be
                LEFT JOIN training_batches tb ON (be.batch_id = tb.id OR be.batch_code = tb.batch_code)
                WHERE (be.emp_id = ? OR UPPER(COALESCE(be.emp_no, '')) IN ({eno_ph}))
                  AND LOWER(COALESCE(be.completion_status, '')) NOT IN ('dropped', 'cancelled')""",
            [emp_id] + eno_vars
        ).fetchall()
    ]

    today_dt = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    basic_end_dt = None
    any_done_end_dt = None
    scheduled_basic_future_dt = None
    any_future_end_dt = None
    any_completed_batch = False
    for br in be_rows:
        cat_l = str(br.get('cat') or '').lower()
        is_adv = ('advance' in cat_l)
        end_dt = _parse_dt(br.get('end_date') or br.get('start_date'))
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

    # Use TPS Basics batch end date if present; otherwise fallback to completed TPS Advance batch end date
    if basic_end_dt is None and any_done_end_dt is not None:
        basic_end_dt = any_done_end_dt
    scheduled_future_end_dt = scheduled_basic_future_dt or any_future_end_dt

    # Automatically mark Stage 1 completed if enrolled in any batch whose day has ended
    eff_stage = compute_effective_tps_stage(emp, enroll_stage=(1 if any_completed_batch else 0))
    stage_label = get_tps_stage_label(eff_stage)

    # Fallback: Stage 1 uploaded evidence timestamp if no batch date present
    if basic_end_dt is None and proofs_by_stage.get(1):
        for pr in reversed(proofs_by_stage[1]):
            dt_ev = _parse_dt(pr.get('uploaded_at'))
            if dt_ev:
                basic_end_dt = dt_ev
                break

    training_completed_str = basic_end_dt.strftime('%d %b %Y') if basic_end_dt else None

    # Fetch certification issue date fallback for Stage 8 actual submission
    cert_issue_dt = None
    cert_rows = cursor.execute(
        'SELECT issue_date FROM certifications WHERE emp_id = ? ORDER BY id DESC',
        (emp_id,)
    ).fetchall()
    for cr in cert_rows:
        cdt = _parse_dt(cr['issue_date'] if isinstance(cr, dict) else cr[0])
        if cdt:
            cert_issue_dt = cdt
            break

    # Resolve earliest actual submission datetime per stage from step_evidence
    actual_dt_by_stage = {}
    for snum_k, p_list in proofs_by_stage.items():
        parsed_pts = []
        for pr in p_list:
            pdt = _parse_dt(pr.get('uploaded_at'))
            if pdt:
                parsed_pts.append(pdt)
        if parsed_pts:
            actual_dt_by_stage[snum_k] = min(parsed_pts)

    if 1 not in actual_dt_by_stage and basic_end_dt is not None:
        actual_dt_by_stage[1] = basic_end_dt
    if 8 not in actual_dt_by_stage and cert_issue_dt is not None:
        actual_dt_by_stage[8] = cert_issue_dt

    # Dynamic & Consecutive Deadline Calculation (Basic Stages 1–8):
    # - Stage 1 (Training): T (0d)
    # - Stage 2 (Study Process): +9d (1 wk + 2d)
    # - Stage 3 (Prioritise Komarigoto): +61d (3d + 2d + 1 wk + 7 wks)
    # - Stage 4 (TPS Board Preparation): +7d (+1 wk)
    # - Stages 5, 6, 7 together (Review & Presentation): +7d (+1 wk shared)
    # - Stage 8 (Certification): +0d after Stages 5-7
    # Rule for next stage base:
    # - Early submission (actual < revised): base = actual submission datetime
    # - On-time (actual == revised): base = revised deadline
    # - Late submission (actual > revised): base = revised deadline (does not extend timeline)
    # - Pending (no submission): base = revised deadline
    STAGE_DURATION_DAYS = {1: 0, 2: 9, 3: 61, 4: 7, 5: 7, 6: 7, 7: 7, 8: 0}
    CUMULATIVE_OFFSETS = {1: 0, 2: 9, 3: 70, 4: 77, 5: 84, 6: 84, 7: 84, 8: 84}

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

        # Stage 1
        orig_dt_map[1] = basic_end_dt
        rev_dt_map[1] = basic_end_dt
        act1 = actual_dt_by_stage.get(1)
        sub_status_map[1] = _status_for(act1, rev_dt_map[1])
        base_next = _next_base(act1, rev_dt_map[1])

        # Sequential Stages 2 -> 3 -> 4
        for s_num in (2, 3, 4):
            dur = STAGE_DURATION_DAYS[s_num]
            orig_dt_map[s_num] = orig_dt_map[s_num - 1] + timedelta(days=dur)
            rev_dt_map[s_num] = base_next + timedelta(days=dur)
            act_s = actual_dt_by_stage.get(s_num)
            sub_status_map[s_num] = _status_for(act_s, rev_dt_map[s_num])
            base_next = _next_base(act_s, rev_dt_map[s_num])

        # Stages 5, 6, 7 share 1 week (+7d) together after Stage 4
        grp_orig = orig_dt_map[4] + timedelta(days=7)
        grp_rev = base_next + timedelta(days=7)
        for s_num in (5, 6, 7):
            orig_dt_map[s_num] = grp_orig
            rev_dt_map[s_num] = grp_rev
            sub_status_map[s_num] = _status_for(actual_dt_by_stage.get(s_num), grp_rev)
        base_after_grp = _next_base(actual_dt_by_stage.get(7), grp_rev)

        # Stage 8 (Certification) & Kaizen Target follow Stages 5-7
        orig_dt_map[8] = grp_orig
        rev_dt_map[8] = base_after_grp
        sub_status_map[8] = _status_for(actual_dt_by_stage.get(8), rev_dt_map[8])

    def _fmt_dt_short(dt_val, include_time=False):
        if dt_val is None:
            return None
        if include_time and (dt_val.hour or dt_val.minute):
            return dt_val.strftime('%d %b %Y %H:%M')
        return dt_val.strftime('%d %b %Y')

    def _compute_deadline_info(s_num, is_met, is_basic=True):
        if not is_basic or s_num not in CUMULATIVE_OFFSETS:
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

        if basic_end_dt is None:
            if scheduled_future_end_dt is not None:
                est_dt = scheduled_future_end_dt + timedelta(days=CUMULATIVE_OFFSETS[s_num])
                est_str = f"Est: {est_dt.strftime('%d %b %Y')}"
                return {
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
            fallback_txt = "Completed (No Date)" if eff_stage >= 1 else "Pending Training"
            return {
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
        return {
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

    basic_stages = []
    advance_stages = []
    for st in TPS_JOURNEY_STAGES:
        snum = st['stage']
        item = {
            "stage": snum,
            "level": st['level'],
            "title": st['title'],
            "label": f"{snum}. {st['title']}",
            "completed": eff_stage >= snum,
            "current": (eff_stage + 1) == snum,
            "proofs": proofs_by_stage.get(snum, [])
        }
        if st['level'] == 'Basic':
            basic_stages.append(item)
        else:
            advance_stages.append(item)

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
    kaizen_dl = _compute_deadline_info(None, met_kaizens, is_basic=False)
    kaizen_gap_entry = {
        "stage": None,
        "item": "Approved Shop-Floor Kaizens (50% of Proposed)",
        "level": "Basic",
        "required": f">= {req_kaizens} APPVD (50% of {proposed_count})" if proposed_count > 0 else "Propose Kaizens & >= 50% APPVD",
        "actual": f"{appvd_count} / {proposed_count} APPVD ({pct_appvd}%)",
        "met": met_kaizens,
        "current": False,
        "is_kaizen": True,
        "proofs": [],
        **kaizen_dl,
    }

    # Build unified 15-stage TPS Journey table with Approved Shop-Floor Kaizens replacing removed stages 4 & 5
    journey_rows = []
    for st in TPS_JOURNEY_STAGES:
        snum = st['stage']
        is_met = eff_stage >= snum
        is_next = (eff_stage + 1) == snum
        req_txt = "Training Completed" if snum == 1 else ("Certified" if snum in (8, 15) else "Completed")
        act_txt = "Completed" if is_met else ("Next Stage" if is_next else "Pending")
        dl_info = _compute_deadline_info(snum, is_met, is_basic=(st['level'] == 'Basic'))
        journey_rows.append({
            "stage": snum,
            "item": f"{snum}. {st['title']}",
            "level": st['level'],
            "required": req_txt,
            "actual": act_txt,
            "met": is_met,
            "current": is_next,
            "is_kaizen": False,
            "proofs": proofs_by_stage.get(snum, []),
            **dl_info,
        })
        if snum == 3:
            journey_rows.append(kaizen_gap_entry)

    role_up = str(emp.get('hierarchy_role') or '').upper()
    is_adv_track = (role_up in TPS_ADVANCE_ROLES) or int(emp.get('target_level') or 2) >= 3
    target_level = 3 if is_adv_track else 2

    relevant_rows = journey_rows if is_adv_track else [r for r in journey_rows if r['level'] == 'Basic']
    unmet_count = sum(1 for r in relevant_rows if not r['met'])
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
        "effective_stage": eff_stage,
        "stage_label": stage_label,
        "training_completed_date": training_completed_str,
        "basic_stages": basic_stages,
        "advance_stages": advance_stages,
        "journey_rows": journey_rows,
        "kaizen_summary": {
            "proposed": proposed_count,
            "approved": appvd_count,
            "required": req_kaizens,
            "pct": pct_appvd,
            "met": met_kaizens
        },
        "gaps": journey_rows
    })

