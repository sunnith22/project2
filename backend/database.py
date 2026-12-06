"""
Database Abstraction Layer for TPS Enterprise Application
Supports Dual-Mode persistence:
1. PostgreSQL (Production corporate network: 10.82.126.44:5432)
2. SQLite (Embedded fallback when offline or in development: backend/tps_database.db)

Automatically translates SQL queries (? to %s) and row formats for seamless cross-database compatibility.
"""

import os
import re
import sqlite3
from pathlib import Path
import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

import psycopg2
from psycopg2 import sql
from psycopg2.extras import RealDictCursor

PSYCOPG2_AVAILABLE = True

try:
    import config
except ImportError:
    try:
        from . import config
    except ImportError:
        import backend.config as config

BASE_DIR = Path(__file__).resolve().parent
SQLITE_PATH = os.path.join(BASE_DIR, 'tps_database.db')

class PostgresCursorWrapper:
    """Wraps psycopg2 cursor to translate SQLite syntax (?) to PostgreSQL (%s) and provide dict rows."""
    def __init__(self, pg_cursor):
        self._cursor = pg_cursor

    def execute(self, query, params=None):
        # Convert SQLite ? placeholders to PostgreSQL %s placeholders.
        # Escape literal % only when params are passed (psycopg2 formats % placeholders iff vars is not None).
        if params is not None:
            pg_query = query.replace('%', '%%').replace('?', '%s')
        else:
            pg_query = query.replace('?', '%s')
        
        # Handle SQLite AUTOINCREMENT in DDL -> SERIAL
        pg_query = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOCOMMIT\b|\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", pg_query, flags=re.IGNORECASE)
        # Handle SQLite INSERT OR IGNORE -> ON CONFLICT DO NOTHING
        if re.search(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", pg_query, flags=re.IGNORECASE):
            pg_query = re.sub(r"\bINSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", pg_query, flags=re.IGNORECASE)
            if not re.search(r"\bON\s+CONFLICT\b", pg_query, flags=re.IGNORECASE):
                pg_query = pg_query.rstrip().rstrip(';') + " ON CONFLICT DO NOTHING"
        # Handle datetime('now') -> NOW()::text and date('now') -> CURRENT_DATE::text
        pg_query = re.sub(r"\bdatetime\('now'\)", "NOW()::text", pg_query, flags=re.IGNORECASE)
        pg_query = re.sub(r"\bdate\('now'\)", "CURRENT_DATE::text", pg_query, flags=re.IGNORECASE)
        # Handle last_insert_rowid()
        pg_query = re.sub(r"\blast_insert_rowid\(\)", "LASTVAL()", pg_query, flags=re.IGNORECASE)

        if params is not None:
            if isinstance(params, (list, tuple)):
                self._cursor.execute(pg_query, params)
            else:
                self._cursor.execute(pg_query, (params,))
        else:
            self._cursor.execute(pg_query)
        return self

    def executemany(self, query, seq_of_params):
        pg_query = query.replace('%', '%%').replace('?', '%s')
        pg_query = re.sub(r"\bdatetime\('now'\)", "NOW()", pg_query, flags=re.IGNORECASE)
        self._cursor.executemany(pg_query, seq_of_params)
        return self

    def fetchone(self):
        row = self._cursor.fetchone()
        if row is None:
            return None
        return dict(row)

    def fetchall(self):
        rows = self._cursor.fetchall()
        return [dict(r) for r in rows]

    @property
    def rowcount(self):
        return self._cursor.rowcount

    @property
    def lastrowid(self):
        return getattr(self._cursor, 'lastrowid', None)

    def close(self):
        self._cursor.close()

class PostgresConnectionWrapper:
    """Wraps psycopg2 connection to mimic sqlite3 connection interface."""
    def __init__(self, pg_conn):
        self._conn = pg_conn
        self.is_postgres = True

    def cursor(self):
        return PostgresCursorWrapper(self._conn.cursor(cursor_factory=RealDictCursor))

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        self._conn.close()

def get_db():
    """
    Returns an active database connection.
    When PostgreSQL is configured (POSTGRES_DB & POSTGRES_USER) or REQUIRE_POSTGRES=true,
    strictly connects ONLY to PostgreSQL (no silent fallback to SQLite).
    """
    pg_host = getattr(config, 'POSTGRES_HOST', '').strip()
    pg_db = getattr(config, 'POSTGRES_DB', '').strip()
    pg_user = getattr(config, 'POSTGRES_USER', '').strip()
    pg_pass = getattr(config, 'POSTGRES_PASSWORD', '').strip()
    pg_port = getattr(config, 'POSTGRES_PORT', '5432')
    require_pg = getattr(config, 'REQUIRE_POSTGRES', False)

    pg_configured = bool(pg_host and pg_db and pg_user)
    if pg_configured or require_pg:
        if not PSYCOPG2_AVAILABLE:
            raise RuntimeError("psycopg2 is required for PostgreSQL mode. Install psycopg2-binary.")
        if not pg_configured:
            raise RuntimeError(
                "PostgreSQL-only mode is enabled (REQUIRE_POSTGRES=true), but POSTGRES_HOST / "
                "POSTGRES_DB / POSTGRES_USER are not configured in backend/.env."
            )
        conn = psycopg2.connect(
            host=pg_host,
            port=pg_port,
            dbname=pg_db,
            user=pg_user,
            password=pg_pass,
            connect_timeout=5
        )
        return PostgresConnectionWrapper(conn)

    # Local development SQLite fallback only when PostgreSQL credentials are not yet configured
    conn = sqlite3.connect(SQLITE_PATH)
    conn.row_factory = sqlite3.Row
    return conn
