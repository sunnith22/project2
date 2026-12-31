"""
Toyota Industries Engine India (TIEI) - Production Database Initialization
Creates all required relational tables for the TPS Competency System.
Zero dummy/synthetic records. Only authentic plant and API-synchronized data is stored.
"""

import sqlite3
import os
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(BASE_DIR, 'tps_database.db')

def ensure_tables(conn):
    """Creates all core relational tables with appropriate schema and constraints."""
    cursor = conn.cursor()

    # 1. Employees Master Table
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS employees (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        emp_no TEXT UNIQUE NOT NULL,
        name TEXT NOT NULL,
        division TEXT,
        working_area TEXT,
        grade TEXT,
        designation TEXT,
        boss_name TEXT,
        current_level INTEGER DEFAULT 1,
        target_level INTEGER DEFAULT 2,
        training_status INTEGER DEFAULT 0,
        pre_test_score REAL DEFAULT 0,
        post_test_score REAL DEFAULT 0,
        assignment_status INTEGER DEFAULT 0,
        presentation_mgr INTEGER DEFAULT 0,
        presentation_vp INTEGER DEFAULT 0,
        presentation_dmd INTEGER DEFAULT 0,
        practitioner_certified INTEGER DEFAULT 0,
        tps_basic_certified INTEGER DEFAULT 0,
        tps_advance_certified INTEGER DEFAULT 0,
        tps_stage INTEGER DEFAULT 0,
        jishuken_1 INTEGER DEFAULT 0,
        jishuken_2 INTEGER DEFAULT 0,
        champion_eval REAL DEFAULT 0,
        champion_certified INTEGER DEFAULT 0,
        kaizens_submitted INTEGER DEFAULT 0,
        kaizens_approved INTEGER DEFAULT 0,
        cost_savings_inr REAL DEFAULT 0,
        kpi_score REAL DEFAULT 70.0,
        hierarchy_role TEXT DEFAULT 'TL',
        hierarchy_rank INTEGER DEFAULT 5,
        reports_to_emp_no TEXT,
        gender TEXT DEFAULT 'Male',
        avatar TEXT,
        password TEXT DEFAULT 'tiei123',
        email TEXT,
        dept_code TEXT,
        last_synced_at TEXT
    )
    ''')

    # 3. Training Attendance Register
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS training_attendance (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER,
        batch_code TEXT,
        emp_id INTEGER,
        emp_no TEXT,
        emp_name TEXT,
        department TEXT,
        session_date TEXT,
        session_topic TEXT,
        status TEXT,
        marked_by TEXT,
        marked_at TEXT,
        remarks TEXT,
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE CASCADE
    )
    ''')

    # 4. Department TPS Proposals & Suggestions (Populated via Suggestions API)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS department_nominations (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        emp_id INTEGER,
        emp_no TEXT,
        emp_name TEXT,
        department TEXT,
        designation TEXT,
        proposed_level TEXT,
        nominated_by TEXT,
        nomination_date TEXT,
        justification TEXT,
        status TEXT,
        batch_code TEXT,
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE SET NULL
    )
    ''')

    # 5. Works-site Struggles & 21 Kaizen Viewpoints Log
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS komarigoto (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        emp_id INTEGER,
        challenge TEXT,
        problem_type TEXT,
        unit TEXT,
        category TEXT,
        current_condition TEXT,
        target_condition TEXT,
        impact TEXT,
        priority INTEGER,
        viewpoints_21 TEXT,
        countermeasures TEXT,
        feasibility TEXT,
        unfeasible_reason TEXT,
        status TEXT,
        kaizen_control_no TEXT,
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE CASCADE
    )
    ''')

    # 6. Official Certifications
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS certifications (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cert_no TEXT UNIQUE,
        emp_id INTEGER,
        emp_name TEXT,
        level_name TEXT,
        issue_date TEXT,
        signatory TEXT,
        status TEXT,
        batch_code TEXT,
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE CASCADE
    )
    ''')

    # 7. Training Batches
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS training_batches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_code TEXT UNIQUE,
        batch_name TEXT,
        category TEXT DEFAULT 'TPS Basics',
        level_name TEXT,
        module_name TEXT,
        trainer_name TEXT,
        venue TEXT,
        start_date TEXT,
        end_date TEXT,
        start_time TEXT DEFAULT '09:00',
        end_time TEXT DEFAULT '17:00',
        capacity INTEGER DEFAULT 20,
        enrolled_count INTEGER DEFAULT 0,
        status TEXT DEFAULT 'Scheduled',
        created_by TEXT,
        created_at TEXT
    )
    ''')

    # 7b. Training Batch Enrollments
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS batch_enrollments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_id INTEGER,
        batch_code TEXT NOT NULL,
        emp_id INTEGER NOT NULL,
        emp_no TEXT NOT NULL,
        emp_name TEXT,
        hierarchy_role TEXT,
        working_area TEXT,
        category TEXT,
        completion_status TEXT DEFAULT 'Enrolled',
        enrolled_by TEXT,
        enrolled_at TEXT,
        UNIQUE(batch_code, emp_no),
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE CASCADE
    )
    ''')

    # 8. Amrut / External Suggestion Kaizen Integration Table
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS kaizen_requests (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        control_no TEXT UNIQUE,
        emp_id INTEGER,
        emp_no TEXT,
        emp_name TEXT,
        work_name TEXT,
        category TEXT,
        line TEXT,
        machine TEXT,
        material_cost REAL DEFAULT 0,
        man_hours_cost REAL DEFAULT 0,
        machine_cost REAL DEFAULT 0,
        total_cost REAL DEFAULT 0,
        status TEXT,
        request_date TEXT,
        month_year TEXT,
        department_no TEXT,
        department_name TEXT,
        points INTEGER DEFAULT 0,
        actions TEXT,
        synced_at TEXT
    )
    ''')

    # 9. Training & Stage Notification Email Audit Logs
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS email_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_code TEXT,
        emp_no TEXT,
        emp_name TEXT,
        recipient_email TEXT,
        mail_type TEXT,
        subject TEXT,
        status TEXT,
        error_message TEXT,
        created_at TEXT
    )
    ''')

    # 10. Periodic Progress Digest Dispatch Deduplication Log
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS digest_dispatches (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        digest_key TEXT UNIQUE,
        digest_type TEXT,
        period_label TEXT,
        recipient_emp_no TEXT,
        recipient_email TEXT,
        status TEXT,
        summary TEXT,
        created_at TEXT
    )
    ''')

    # 11. Action Learning Presentation Boards (Excel Sheet Entry -> Auto Slides)
    cursor.execute('''
    CREATE TABLE IF NOT EXISTS presentation_boards (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        emp_id INTEGER UNIQUE,
        emp_no TEXT,
        emp_name TEXT,
        board_json TEXT,
        workflow_status TEXT DEFAULT 'Draft',
        submitted_to_manager_at TEXT,
        submitted_to_manager_by TEXT,
        manager_emp_no TEXT,
        manager_name TEXT,
        manager_approved_at TEXT,
        manager_approved_by TEXT,
        manager_remarks TEXT,
        manager_remarks_at TEXT,
        submitted_to_trainer_at TEXT,
        submitted_to_trainer_by TEXT,
        trainer_emp_no TEXT,
        trainer_name TEXT,
        trainer_submitted_at TEXT,
        trainer_submitted_by TEXT,
        updated_by TEXT,
        updated_at TEXT,
        created_at TEXT,
        FOREIGN KEY (emp_id) REFERENCES employees (id) ON DELETE CASCADE
    )
    ''')

    conn.commit()

def _list_columns(conn, table_name):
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

def ensure_app_schema(conn):
    """Upgrades existing SQLite/PostgreSQL tables with any newly introduced schema columns."""
    ensure_tables(conn)
    cursor = conn.cursor()

    emp_cols = _list_columns(conn, 'employees')
    if 'grade' not in emp_cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN grade TEXT")
    if 'tps_basic_certified' not in emp_cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_basic_certified INTEGER DEFAULT 0")
    if 'tps_advance_certified' not in emp_cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_advance_certified INTEGER DEFAULT 0")
    if 'tps_stage' not in emp_cols:
        cursor.execute("ALTER TABLE employees ADD COLUMN tps_stage INTEGER DEFAULT 0")

    batch_cols = _list_columns(conn, 'training_batches')
    for col, col_def in [
        ('batch_name', 'TEXT'),
        ('level_name', 'TEXT'),
        ('module_name', 'TEXT'),
        ('category', "TEXT DEFAULT 'TPS Basics'"),
        ('start_time', "TEXT DEFAULT '09:00'"),
        ('end_time', "TEXT DEFAULT '17:00'"),
        ('created_by', 'TEXT'),
        ('created_at', 'TEXT')
    ]:
        if col not in batch_cols:
            cursor.execute(f"ALTER TABLE training_batches ADD COLUMN {col} {col_def}")

    cert_cols = _list_columns(conn, 'certifications')
    if 'batch_code' not in cert_cols:
        cursor.execute("ALTER TABLE certifications ADD COLUMN batch_code TEXT")

    att_cols = _list_columns(conn, 'training_attendance')
    for col, col_def in [
        ('batch_id', 'INTEGER'),
        ('department', 'TEXT'),
        ('session_date', 'TEXT'),
        ('session_topic', 'TEXT')
    ]:
        if col not in att_cols:
            cursor.execute(f"ALTER TABLE training_attendance ADD COLUMN {col} {col_def}")

    kzn_cols = _list_columns(conn, 'kaizen_requests')
    for col, col_def in [
        ('emp_no', 'TEXT'),
        ('month_year', 'TEXT'),
        ('department_no', 'TEXT'),
        ('department_name', 'TEXT'),
        ('points', 'INTEGER DEFAULT 0'),
        ('actions', 'TEXT'),
        ('synced_at', 'TEXT')
    ]:
        if col not in kzn_cols:
            cursor.execute(f"ALTER TABLE kaizen_requests ADD COLUMN {col} {col_def}")

    kom_cols = _list_columns(conn, 'komarigoto')
    for col, col_def in [
        ('kaizen_control_no', 'TEXT'),
        ('problem_type', 'TEXT'),
        ('unit', 'TEXT'),
    ]:
        if col not in kom_cols:
            cursor.execute(f"ALTER TABLE komarigoto ADD COLUMN {col} {col_def}")

    pb_cols = _list_columns(conn, 'presentation_boards')
    for col, col_def in [
        ('workflow_status', "TEXT DEFAULT 'Draft'"),
        ('submitted_to_manager_at', 'TEXT'),
        ('submitted_to_manager_by', 'TEXT'),
        ('manager_emp_no', 'TEXT'),
        ('manager_name', 'TEXT'),
        ('manager_approved_at', 'TEXT'),
        ('manager_approved_by', 'TEXT'),
        ('manager_remarks', 'TEXT'),
        ('manager_remarks_at', 'TEXT'),
        ('submitted_to_trainer_at', 'TEXT'),
        ('submitted_to_trainer_by', 'TEXT'),
        ('trainer_emp_no', 'TEXT'),
        ('trainer_name', 'TEXT'),
        ('trainer_submitted_at', 'TEXT'),
        ('trainer_submitted_by', 'TEXT'),
    ]:
        if col not in pb_cols:
            cursor.execute(f"ALTER TABLE presentation_boards ADD COLUMN {col} {col_def}")

    conn.commit()

    # On PostgreSQL, widen legacy VARCHAR(n) columns (e.g., kaizen work_name VARCHAR(255))
    # to unbounded TEXT so long API payloads never raise StringDataRightTruncation.
    if getattr(conn, 'is_postgres', False):
        target_text_cols = {
            'kaizen_requests': {
                'emp_no', 'emp_name', 'work_name', 'category', 'line', 'machine',
                'status', 'request_date', 'month_year', 'department_no', 'department_name'
            },
            'employees': {'name', 'working_area', 'designation', 'boss_name', 'email', 'dept_code'},
            'komarigoto': {'challenge', 'category', 'kaizen_control_no'},
            'batch_enrollments': {'emp_name', 'working_area', 'completion_status'},
            'training_batches': {'batch_name', 'level_name', 'module_name', 'venue', 'trainer_name', 'created_by'}
        }
        try:
            varchar_rows = cursor.execute(
                "SELECT table_name, column_name FROM information_schema.columns "
                "WHERE table_schema = 'public' AND data_type = 'character varying' "
                "AND table_name IN ('kaizen_requests', 'employees', 'komarigoto', 'batch_enrollments', 'training_batches')"
            ).fetchall()
            for vr in varchar_rows:
                t_name = vr['table_name'] if isinstance(vr, dict) else vr[0]
                c_name = vr['column_name'] if isinstance(vr, dict) else vr[1]
                if c_name in target_text_cols.get(t_name, set()):
                    cursor.execute(f"ALTER TABLE {t_name} ALTER COLUMN {c_name} TYPE TEXT")
            conn.commit()
        except Exception as widen_err:
            print(f"[INIT_DB NOTICE] PostgreSQL column widen check: {widen_err}")
            try:
                conn.rollback()
            except Exception:
                pass

        # Keep PostgreSQL SERIAL sequences in sync with existing max(id)
        for seq_tbl in (
            'employees', 'training_batches', 'batch_enrollments',
            'training_attendance', 'department_nominations', 'certifications',
            'komarigoto', 'kaizen_requests', 'email_logs', 'digest_dispatches',
            'presentation_boards'
        ):
            try:
                cursor.execute(
                    f"SELECT setval(pg_get_serial_sequence('{seq_tbl}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {seq_tbl}), 0) + 1, false)"
                )
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

def upgrade_and_seed_hierarchy(conn):
    """Ensures schema integrity and guarantees essential plant administration role exists."""
    ensure_tables(conn)
    cursor = conn.cursor()

    # Ensure TPS Coordinator exists for attendance administration
    coord = cursor.execute("SELECT id FROM employees WHERE emp_no = 'TPS001'").fetchone()
    if not coord:
        cursor.execute("""
            INSERT INTO employees (
                emp_no, name, division, working_area, designation, boss_name,
                hierarchy_role, hierarchy_rank, reports_to_emp_no, gender,
                current_level, target_level, training_status,
                password, email, last_synced_at
            ) VALUES (
                'TPS001', 'RAKSHITH PRABHU', 'GD', 'TPS COORDINATION OFFICE',
                'TPS Coordinator', 'Section Head', 'TPS_COORDINATOR', 7,
                'MGR001', 'Male', 1, 2, 0, 'tiei123',
                'rakshith.prabhu@tiei.toyota-industries.com', datetime('now')
            )
        """)
        conn.commit()

def init_db(reset=False):
    """Initializes clean database schema with zero dummy records."""
    conn = sqlite3.connect(DB_PATH)
    ensure_tables(conn)
    upgrade_and_seed_hierarchy(conn)
    conn.close()
    print("Clean production database schema initialized successfully! Zero dummy data present.")

if __name__ == '__main__':
    init_db()
