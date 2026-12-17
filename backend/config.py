"""
TIEI API & Database Backend Configuration
Configures external HRMS / ERP Employee API (API 1) and Suggestions / Kaizen API (API 2),
auto-synchronization on startup, periodic background polling, and PostgreSQL/SQLite persistence.
"""

import json
import os
from pathlib import Path

# Load .env file(s) if present: backend/.env overrides workspace root .env cleanly
BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent


def _load_env_files(paths):
    for env_path in paths:
        if not env_path.exists():
            continue
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith('#') or '=' not in line:
                    continue
                if line.startswith('export '):
                    line = line[7:].strip()
                key, val = line.split('=', 1)
                os.environ.setdefault(key.strip(), val.strip().strip('"').strip("'"))


_load_env_files([BASE_DIR / '.env', ROOT_DIR / '.env'])


def _parse_json_dict_env(env_name):
    raw = os.environ.get(env_name, "").strip()
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


# ==============================================================================
# 1. API 1 — TIEI HRMS / ERP EMPLOYEE DETAILS API SETTINGS
# ==============================================================================
TIEI_EMP_API_URL = os.environ.get("TIEI_EMP_API_URL", "").strip()
TIEI_EMP_API_KEY = os.environ.get("TIEI_EMP_API_KEY", "").strip()
TIEI_EMP_API_HEADERS = _parse_json_dict_env("TIEI_EMP_API_HEADERS")

# Optional secondary Employee Department API (supplies ONLY EMP_NO -> DEP_DEPTNAME)
TIEI_EMP_DEPT_API_URL = os.environ.get("TIEI_EMP_DEPT_API_URL", "").strip()
TIEI_EMP_DEPT_API_KEY = os.environ.get("TIEI_EMP_DEPT_API_KEY", "").strip()
TIEI_EMP_DEPT_API_HEADERS = _parse_json_dict_env("TIEI_EMP_DEPT_API_HEADERS")

# ==============================================================================
# 2. API 2 — TIEI SUGGESTIONS / KAIZEN / REMAINING DATA API SETTINGS
# ==============================================================================
TIEI_KAIZEN_API_URL = os.environ.get("TIEI_KAIZEN_API_URL", "").strip()
TIEI_KAIZEN_API_KEY = os.environ.get("TIEI_KAIZEN_API_KEY", "").strip()
TIEI_KAIZEN_API_HEADERS = _parse_json_dict_env("TIEI_KAIZEN_API_HEADERS")

# Timeout for API HTTP requests in seconds
API_TIMEOUT_SECONDS = int(os.environ.get("TIEI_EMP_API_TIMEOUT", os.environ.get("TIEI_API_TIMEOUT", "45")))

# ==============================================================================
# 3. AUTOMATIC SYNCHRONIZATION BEHAVIORS
# ==============================================================================
AUTO_SYNC_ON_STARTUP = os.environ.get("AUTO_SYNC_ON_STARTUP", "true").lower() in ("true", "1", "yes")
BACKGROUND_SYNC_INTERVAL_HOURS = float(os.environ.get("BACKGROUND_SYNC_INTERVAL_HOURS", "1"))
DYNAMIC_LOGIN_SYNC = os.environ.get("DYNAMIC_LOGIN_SYNC", "true").lower() in ("true", "1", "yes")

LOCAL_FALLBACK_FILE = os.environ.get(
    "LOCAL_FALLBACK_FILE",
    str(BASE_DIR / "tiei_employees_cache.json")
)
EMP_DEPT_LOCAL_FALLBACK_FILE = os.environ.get(
    "EMP_DEPT_LOCAL_FALLBACK_FILE",
    str(BASE_DIR / "tiei_emp_depts_cache.json")
)
KAIZEN_LOCAL_FALLBACK_FILE = os.environ.get(
    "KAIZEN_LOCAL_FALLBACK_FILE",
    str(BASE_DIR / "tiei_kaizens_cache.json")
)

# ==============================================================================
# 4. POSTGRESQL ENTERPRISE DATABASE SETTINGS
# ==============================================================================
POSTGRES_HOST = os.environ.get("POSTGRES_HOST", "10.82.126.44").strip()
POSTGRES_PORT = int(os.environ.get("POSTGRES_PORT", "5432"))
POSTGRES_DB = os.environ.get("POSTGRES_DB", "").strip()
POSTGRES_USER = os.environ.get("POSTGRES_USER", "").strip()
POSTGRES_PASSWORD = os.environ.get("POSTGRES_PASSWORD", "").strip()
REQUIRE_POSTGRES = os.environ.get("REQUIRE_POSTGRES", "false").lower() in ("true", "1", "yes")

# ==============================================================================
# 5. SMTP EMAIL NOTIFICATION SETTINGS
# ==============================================================================
SMTP_ENABLED = os.environ.get("SMTP_ENABLED", "true").lower() in ("true", "1", "yes")
SMTP_HOST = os.environ.get("SMTP_HOST", "").strip()
SMTP_PORT = int(os.environ.get("SMTP_PORT", "587") or 587)
SMTP_USE_TLS = os.environ.get("SMTP_USE_TLS", "true").lower() in ("true", "1", "yes")
SMTP_USE_SSL = os.environ.get("SMTP_USE_SSL", "false").lower() in ("true", "1", "yes")
SMTP_USER = os.environ.get("SMTP_USER", "").strip()
SMTP_PASSWORD = os.environ.get("SMTP_PASSWORD", "").strip()
SMTP_FROM_EMAIL = os.environ.get("SMTP_FROM_EMAIL", "").strip() or SMTP_USER or "tps-portal@tiei.toyota-industries.com"
SMTP_FROM_NAME = os.environ.get("SMTP_FROM_NAME", "TIEI TPS Competency Portal").strip()
SMTP_TIMEOUT = int(os.environ.get("SMTP_TIMEOUT", "15") or 15)
EMAIL_FALLBACK_TO_BOSS = os.environ.get("EMAIL_FALLBACK_TO_BOSS", "true").lower() in ("true", "1", "yes")
PROGRESS_DIGEST_ENABLED = os.environ.get("PROGRESS_DIGEST_ENABLED", "true").lower() in ("true", "1", "yes")
