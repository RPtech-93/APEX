"""What the signed-in user may open (sidebar, Universe, page guard) — services/page_access.py.

GET /access/me                      the caller's access (frontend hides what isn't allowed)
GET /access/check?page=<id>         {"allowed": bool} — used by the Next middleware before a gated page loads

The tool APIs themselves are guarded too (guard_tool_apis, registered in app.py), so hiding a
page is never the only protection.
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request

from services import page_access
from services.rbac_decorators import current_identity

logger = logging.getLogger("apex.access")
access_bp = Blueprint("access", __name__)

# API prefix -> page id. My Files is not here: its API (/filehub) is also used by the chats.
TOOL_API_PAGES = {"/pdf-extractor/": "pdf-extractor", "/po-tracker/": "inventory-hub"}

# Utilities (Parquet Converter, /parquet/*) — only these people. Keep in sync with frontend/lib/utilityViewers.js.
UTILITY_VIEWERS = {"jeetendra.dhakane@rptechindia.com", "mridul.shangari@rptechindia.com",
                   "prarthana.bhalerao@rptechindia.com"}


@access_bp.route("/access/me")
def access_me():
    email, _ = current_identity()
    if not email:
        return jsonify({"error": "Unauthorized"}), 401
    acc = page_access.for_email(email)
    return jsonify({"all": acc["all"], "sales": acc["sales"], "pages": acc["pages"]})


@access_bp.route("/access/check")
def access_check():
    email, _ = current_identity()
    page = (request.args.get("page") or "").strip()
    if not email:
        return jsonify({"allowed": False}), 401
    return jsonify({"allowed": page_access.can_open_page(email, page)})


def guard_tool_apis():
    """before_request: refuse a tool's API to users without that page (403 JSON)."""
    if request.path.startswith("/parquet/") and request.method != "OPTIONS":
        email, _ = current_identity()
        if (email or "").strip().lower() in UTILITY_VIEWERS:
            return None
        return jsonify({"error": "You don't have access to the Parquet Converter.", "access_denied": True}), 403
    page = next((p for prefix, p in TOOL_API_PAGES.items() if request.path.startswith(prefix)), None)
    if page is None or request.method == "OPTIONS":
        return None
    email, _ = current_identity()
    try:
        if email and page_access.can_open_page(email, page):
            return None
    except Exception as exc:
        logger.error("[Access] check failed for %s %s: %s", email, request.path, exc)
    name = page_access.PAGES.get(page, page)
    return jsonify({"error": f"You don't have access to {name}. Ask an Apex admin to give it to you.",
                    "access_denied": True}), 403
