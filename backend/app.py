"""
Toyota Industries Engine India (TIEI) - TPS Competency Portal
Modular Flask Application Entry Point
"""

import os
import sys
import threading

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import config
from flask import Flask, jsonify, request
from werkzeug.exceptions import HTTPException
from core import TEMPLATE_DIR, STATIC_DIR, UPLOAD_FOLDER, UPLOAD_AVATAR_FOLDER, get_db
from init_db import ensure_app_schema
from emp_sync import (
    fetch_and_sync_from_api,
    start_background_sync_scheduler,
    mark_startup_sync_pending,
    mark_startup_sync_done
)
from kaizen_sync import fetch_and_sync_kaizens_from_api
from digest_mailer import run_due_progress_digests
from routes.auth_sync_routes import auth_bp
from routes.dashboard_routes import dashboard_bp
from routes.employees_routes import employees_bp
from routes.batches_kaizen_routes import batches_kaizen_bp

app = Flask(__name__, template_folder=TEMPLATE_DIR, static_folder=STATIC_DIR)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['UPLOAD_AVATAR_FOLDER'] = UPLOAD_AVATAR_FOLDER
app.config['TEMPLATES_AUTO_RELOAD'] = True

app.register_blueprint(auth_bp)
app.register_blueprint(dashboard_bp)
app.register_blueprint(employees_bp)
app.register_blueprint(batches_kaizen_bp)


@app.errorhandler(Exception)
def handle_api_exception(err):
    if isinstance(err, HTTPException):
        if request.path.startswith('/api/'):
            return jsonify({"success": False, "error": err.description}), err.code
        return err
    app.logger.exception("Unhandled error on %s", request.path)
    if request.path.startswith('/api/'):
        return jsonify({"success": False, "error": str(err)}), 500
    raise err

# Ensure schema migrations apply cleanly at startup
try:
    _init_conn = get_db()
    ensure_app_schema(_init_conn)
    _init_conn.close()
except Exception as _schema_err:
    print(f"[TIEI BACKEND NOTICE] Schema init check: {_schema_err}")


def _scheduled_kaizen_sync(conn):
    if getattr(config, 'TIEI_KAIZEN_API_URL', ''):
        res = fetch_and_sync_kaizens_from_api(conn)
        print(
            f"[TIEI KAIZEN SYNC BACKGROUND] Periodic sync complete: "
            f"{res.get('valid_processed')} processed ({res.get('new_inserted')} new, {res.get('updated')} updated)."
        )


start_background_sync_scheduler(get_db, extra_sync_fns=[_scheduled_kaizen_sync, run_due_progress_digests])

_emp_startup_ready = bool(config.TIEI_EMP_API_URL or os.path.exists(getattr(config, 'LOCAL_FALLBACK_FILE', '')))
_kaizen_startup_ready = bool(
    getattr(config, 'TIEI_KAIZEN_API_URL', '') or os.path.exists(getattr(config, 'KAIZEN_LOCAL_FALLBACK_FILE', ''))
)
if config.AUTO_SYNC_ON_STARTUP and (_emp_startup_ready or _kaizen_startup_ready):
    if _emp_startup_ready:
        mark_startup_sync_pending()

    def initial_startup_sync():
        if _emp_startup_ready:
            try:
                print("[TIEI BACKEND] Auto-connecting to Employee Details API (API 1) on startup...")
                conn = get_db()
                res = fetch_and_sync_from_api(conn)
                conn.close()
                print(
                    f"[TIEI BACKEND] API 1 sync completed ({res.get('source')}): {res.get('valid_processed')} records "
                    f"({res.get('new_inserted')} new, {res.get('updated')} updated, "
                    f"{res.get('non_default_depts')}/{res.get('valid_processed')} with dept; sample: {res.get('sample_dept')})."
                )
            except Exception as e:
                print(f"[TIEI BACKEND NOTICE] API 1 startup sync skipped: {e}")
            finally:
                mark_startup_sync_done()

        if _kaizen_startup_ready:
            try:
                print("[TIEI BACKEND] Auto-connecting to Suggestions / Kaizen API (API 2) on startup...")
                conn = get_db()
                res = fetch_and_sync_kaizens_from_api(conn)
                conn.close()
                print(
                    f"[TIEI BACKEND] API 2 sync completed: {res.get('valid_processed')} records "
                    f"({res.get('new_inserted')} new, {res.get('updated')} updated)."
                )
            except Exception as e:
                print(f"[TIEI BACKEND NOTICE] API 2 startup sync skipped: {e}")

    threading.Thread(target=initial_startup_sync, daemon=True, name="TIEI_Startup_Sync").start()


if __name__ == '__main__':
    host = os.environ.get('HOST', '0.0.0.0')
    port = int(os.environ.get('PORT', 8144))
    print(f"Starting Toyota Industries Engine India TPS LMS Live Application on http://{host}:{port} ...")
    app.run(host=host, port=port, debug=False)
