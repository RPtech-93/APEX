"""Apex application factory."""
import logging
import os
import sys
import threading
import requests as _requests
from datetime import timedelta
from flask import Flask, request
from flask_cors import CORS

sys.dont_write_bytecode = True
APEX_ROOT = os.path.abspath(os.path.dirname(__file__))
if APEX_ROOT not in sys.path:
    sys.path.insert(0, APEX_ROOT)

from config import Config
from errors import register_error_handlers
from extensions import init_extensions


def create_app(config: Config | None = None) -> Flask:
    if config is None:
        config = Config()

    app = Flask(__name__)  # No static/template folder — Next.js handles frontend

    CORS(app,
         origins=["https://apex.rptechindia.com", "http://localhost:3000",
                  "http://192.168.10.54:3000", "https://192.168.10.54:3000",
                  "https://localhost:3001", "https://192.168.10.54:3001"],
         supports_credentials=True,
         allow_headers=["Content-Type", "Authorization"],
         methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"])

    app.secret_key = config.FLASK_SECRET_KEY
    app.permanent_session_lifetime = timedelta(days=26)
    app.config["SESSION_PERMANENT"] = False
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = None
    app.config["SESSION_COOKIE_SECURE"] = False
    app.config["DEBUG"] = os.getenv("FLASK_DEBUG", "false").lower() == "true"

    init_extensions(app, config)

    from extensions import digest_scheduler
    digest_scheduler.start()

    from blueprints.auth import auth_bp
    from blueprints.sap import sap_bp
    from blueprints.assistant import assistant_bp
    from blueprints.admin import admin_bp
    from blueprints.pdf_extractor import pdf_extractor_bp
    from blueprints.po_tracker import po_tracker_bp
    from blueprints.parquet import parquet_bp
    from blueprints.file_hub import file_hub_bp
    from blueprints.projects import projects_bp
    from blueprints.ocr import ocr_bp
    from blueprints.agents import agents_bp
    from blueprints.wh_api import wh_api_bp
    from blueprints.access import access_bp, guard_tool_apis

    app.register_blueprint(auth_bp, url_prefix="/auth")
    app.register_blueprint(admin_bp, url_prefix="/admin")
    for bp in (sap_bp, assistant_bp, pdf_extractor_bp, po_tracker_bp, parquet_bp, file_hub_bp, projects_bp, ocr_bp, agents_bp, wh_api_bp, access_bp):
        app.register_blueprint(bp)
    # PDF Extractor / Inventory Hub APIs: only for users given that page (Admin → Access)
    app.before_request(guard_tool_apis)

    @app.before_request
    def _remember_caller():
        # who is asking, for the Request logs page (services/request_log.py)
        from services import request_log
        from services.rbac_decorators import current_identity
        try:
            email, _ = current_identity()
        except Exception:
            email = ""
        request_log.set_caller(email or "anon", request.path)

    @app.after_request
    def _record_usage(response):
        # which section each user used, for the daily usage email (services/usage_log.py)
        if response.status_code < 400 and request.method in ("GET", "POST"):
            from services import usage_log
            from services.rbac_decorators import current_identity
            try:
                email, _ = current_identity()
            except Exception:
                email = ""
            use_case = ""
            if request.path.startswith("/assistant/"):
                use_case = (request.get_json(silent=True) or {}).get("use_case", "") if request.is_json \
                    else request.form.get("use_case", "")
            usage_log.record(email, request.method, request.path, use_case)
        return response

    from services import usage_log as _usage_log
    _usage_log.start_scheduler()

    @app.route("/health")
    def health_check():
        from flask import jsonify as _json
        import extensions as _ext
        checks = {}; overall = "ok"
        try:
            rc = _ext.redis_client
            if rc and rc.enabled: rc.client.ping(); checks["redis"] = {"status":"ok"}
            else: checks["redis"] = {"status":"fallback"}
        except Exception as exc:
            checks["redis"] = {"status":"error","error":str(exc)[:120]}; overall = "degraded"
        try:
            hana_host = os.getenv("HANA_HOST","")
            checks["sap_hana"] = {"status":"configured" if hana_host else "not_configured"}
        except: pass
        return _json({"status":overall,"checks":checks}), (200 if overall=="ok" else 503)

    register_error_handlers(app)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    _warmup_models()
    return app


def _warmup_models():
    """Load all allowed models into memory at startup and keep them loaded forever
    (keep_alive: -1) — avoids the multi-minute reload delay on qwen2.5:72b after idle.
    On vLLM the models are always loaded; this just checks they're being served."""
    import llm_config
    from services import llm_client
    logging.getLogger("apex").info("[LLM] backend config: %s", llm_config.summary())

    def _ping(model_name):
        try:
            llm_client.warmup(model_name)
            logging.getLogger("apex").info("[Warmup] %s loaded into memory", model_name)
        except Exception as exc:
            logging.getLogger("apex").warning("[Warmup] %s failed: %s", model_name, exc)

    # qwen2.5:72b is deliberately NOT warmed up here -- it stays lazy-loaded
    # (see blueprints/assistant.py _keep_alive_for) so it can fully unload
    # when idle and free GPU memory for other heavy work (e.g. OCR table
    # models). 7b/30b are small enough to stay resident forever.
    for model_name in llm_config.WARMUP_MODELS:
        threading.Thread(target=_ping, args=(model_name,), daemon=True).start()


if __name__ == "__main__":
    _app = create_app()
    _app.run(host="0.0.0.0", port=8005, debug=False, threaded=True)