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
    return role in TPS_ADVANCE_ROLES and (int(emp.get('champion_certified') or 0) == 1 or int(emp.get('practitioner_certified') or 0) == 1 or int(emp.get('current_level') or 1) >= 2)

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

