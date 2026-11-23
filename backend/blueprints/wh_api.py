"""Read-only warehouse data APIs for n8n (same server). n8n never gets SAP credentials.

    GET  /api/wh/order-status?doc=<delivery or invoice no>
    GET  /api/wh/briefing?plant=<plant>&date=<YYYY-MM-DD, default yesterday>
    POST /api/wh/approval   {"to": [...], "subject": "...", "body": "..."}  -> Approvals list, nothing sent

Every request must:
    - come straight from this machine (127.0.0.1 / ::1) with NO proxy headers — the staging
      frontend (port 3002, reachable on the LAN) forwards /api/* to this backend, so those
      requests also arrive from 127.0.0.1 but carry X-Forwarded-For and are refused;
    - carry X-API-Key = WH_API_KEY from backend/.env (no key configured = every call refused).
Every call (allowed or refused) is logged to logs/wh_api_calls.log: when, IP, endpoint,
document/plant/date, result — never customer names, e-mail subjects or bodies.
SAP access is read-only (services/hana_readonly.py); all numbers are computed in code.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import time
import uuid

from flask import Blueprint, g, jsonify, request

from services import wh_dispatch

wh_api_bp = Blueprint("wh_api", __name__, url_prefix="/api/wh")
logger = logging.getLogger("apex.wh_api")
call_log = logging.getLogger("apex.wh_api.calls")

LOCAL_ADDRS = {"127.0.0.1", "::1", "::ffff:127.0.0.1"}
PROXY_HEADERS = ("X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto", "X-Forwarded-Port",
                 "X-Real-Ip", "Forwarded", "Via")
AGENT_ID = "warehouse"
REQUESTER = "n8n-api"            # shown as "requested by" in Approvals
DEFAULT_PLANT = "2000"           # UNCONFIRMED — waiting for the user's decision
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def _setup_call_log():
    if call_log.handlers:
        return
    path = os.getenv("WH_API_CALL_LOG") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "logs", "wh_api_calls.log")
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        h = logging.FileHandler(path)
        h.setFormatter(logging.Formatter("%(message)s"))
        call_log.addHandler(h)
        call_log.setLevel(logging.INFO)
    except OSError:
        logger.exception("[WH API] cannot open the call log; calls are logged to the app log only")


_setup_call_log()


def _log(status, **extra):
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "id": getattr(g, "wh_call_id", None),
           "ip": request.remote_addr, "method": request.method, "path": request.path,
           "workflow": (request.headers.get("X-Workflow") or "")[:60] or None,
           "status": status, "ms": int((time.monotonic() - getattr(g, "wh_t0", time.monotonic())) * 1000), **extra}
    call_log.info(json.dumps(rec, default=str))
    logger.info("[WH API] %s %s -> %s %s", request.method, request.path, status,
                {k: v for k, v in extra.items() if k in ("reason", "doc", "plant", "date", "approval_id")})


def _refuse(code, reason, msg):
    _log(code, reason=reason, refused=True)
    return jsonify({"error": msg}), code


@wh_api_bp.before_request
def _guard():
    g.wh_t0, g.wh_call_id = time.monotonic(), uuid.uuid4().hex[:10]
    if request.remote_addr not in LOCAL_ADDRS:
        return _refuse(403, "non_local_ip", "only local callers are allowed")
    if any(h in request.headers for h in PROXY_HEADERS):
        return _refuse(403, "proxied", "proxied requests are not allowed; call 127.0.0.1:8025 directly")
    expected = os.getenv("WH_API_KEY", "")
    if len(expected) < 32:
        return _refuse(503, "no_key_configured", "API key not configured on the server")
    given = request.headers.get("X-API-Key", "")
    if not given or not hmac.compare_digest(given.encode(), expected.encode()):
        return _refuse(401, "bad_or_missing_key", "missing or wrong X-API-Key")
    return None


def _sap_error(exc, **ctx):
    logger.exception("[WH API] SAP query failed (%s)", ctx)
    _log(502, reason="sap_error", error=type(exc).__name__, **ctx)
    return jsonify({"error": "SAP could not be queried right now"}), 502


@wh_api_bp.route("/order-status", methods=["GET"])
def order_status():
    raw = request.args.get("doc", "")
    try:
        doc = wh_dispatch.normalize_doc(raw)
    except wh_dispatch.BadInput as exc:
        _log(400, reason="bad_input")
        return jsonify({"error": str(exc)}), 400
    try:
        out = wh_dispatch.order_status(doc)
    except wh_dispatch.NotFound as exc:
        _log(404, doc=doc)
        return jsonify({"doc": doc, "error": str(exc)}), 404
    except Exception as exc:
        return _sap_error(exc, doc=doc)
    _log(200, doc=doc, doc_type=out["doc_type"], stuck_at=out["stuck_at"])
    return jsonify(out)


@wh_api_bp.route("/briefing", methods=["GET"])
def briefing():
    plant_given = request.args.get("plant")
    plant = plant_given or DEFAULT_PLANT
    day = request.args.get("date") or None
    try:
        out = wh_dispatch.briefing(plant, day)
    except wh_dispatch.BadInput as exc:
        _log(400, reason="bad_input", plant=plant, date=day)
        return jsonify({"error": str(exc)}), 400
    except Exception as exc:
        return _sap_error(exc, plant=plant, date=day)
    if not plant_given:
        out["plant_note"] = f"no plant given: used default {DEFAULT_PLANT} (UNCONFIRMED default)"
    _log(200, plant=out["plant"], date=out["date"], counts=out["counts"],
         stuck={k: v.get("total", v.get("without_docket")) for k, v in out["stuck"].items()})
    return jsonify(out)


@wh_api_bp.route("/approval", methods=["POST"])
def approval():
    from services import agent_policy, agent_store
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        _log(400, reason="bad_json")
        return jsonify({"error": "send JSON: {to, subject, body}"}), 400
    to = data.get("to")
    to = [to] if isinstance(to, str) else to
    to = [str(a).strip() for a in (to or []) if str(a).strip()][:20]
    subject = str(data.get("subject") or "").strip()[:200]
    body = str(data.get("body") or "").strip()[:20000]
    domains = sorted({a.rsplit("@", 1)[-1].lower() for a in to if "@" in a})
    if not to or any(not _EMAIL_RE.match(a) for a in to) or not subject or not body:
        _log(400, reason="bad_input", to_count=len(to), to_domains=domains)
        return jsonify({"error": "need valid 'to' address(es), 'subject' and 'body'"}), 400
    run_id = "n8n-" + g.wh_call_id
    try:   # same hard rule as the agents: only @rptechindia.com (checked again before sending)
        agent_policy.check_recipients(to, where="wh_api.approval", agent_id=AGENT_ID,
                                      requested_by=REQUESTER, run_id=run_id)
        aid = agent_store.add_approval(AGENT_ID, run_id, REQUESTER, "email", f"Email: {subject}",
                                       {"to": to, "subject": subject, "body": body, "source": "n8n",
                                        "workflow": (request.headers.get("X-Workflow") or "")[:60] or None})
    except agent_policy.PolicyError as exc:
        _log(403, reason="policy_external_recipient", to_count=len(to), to_domains=domains)
        return jsonify({"error": str(exc), "status": "refused"}), 403
    _log(201, approval_id=aid, to=to, to_count=len(to))
    return jsonify({"approval_id": aid, "status": "pending", "agent": AGENT_ID,
                    "note": "Saved to Apex > Approvals. Nothing has been sent; a Warehouse approver must approve it."}), 201
