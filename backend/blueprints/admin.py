"""Admin blueprint — user management, permissions, audit log."""
from __future__ import annotations
import functools, logging, os, time
from flask import Blueprint, jsonify, request, session
from services.rbac_decorators import admin_required, login_required, current_identity
import services.rbac_service as rbac

logger = logging.getLogger("apex.admin")
admin_bp = Blueprint("admin", __name__)

VALID_ROLES = ("admin", "manager", "MD", "developer", "tester", "employee")
ROOT_ADMIN_EMAIL = "admin@rptechindia.com"

def admin_route(rule, **kwargs):
    """Registers a route guarded by login_required + admin_required in one line."""
    def deco(fn):
        fn = admin_required(login_required(fn))
        return admin_bp.route(rule, **kwargs)(fn)
    return deco

def _require_user(user_id):
    """Fetch a user by id, or a ready-made 404 JSON response if missing."""
    user = rbac.get_user_by_id(user_id)
    if not user:
        return None, (jsonify({"error": "User not found"}), 404)
    return user, None

def _send_email(to, subject, body):
    try:
        import smtplib
        from email.mime.text import MIMEText
        host, user, pwd = os.getenv("SMTP_HOST", ""), os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
        if not host:
            return False
        msg = MIMEText(body, "html")
        msg["Subject"], msg["From"], msg["To"] = subject, user, to
        with smtplib.SMTP_SSL(host, 465) as s:
            s.login(user, pwd)
            s.sendmail(user, [to], msg.as_string())
        return True
    except Exception as e:
        logger.warning("[Email] %s", e)
        return False

def _send_set_password(email, name, url):
    return _send_email(email, "APEX — Set Your Password",
                        f"<p>Hi {name},</p><p><a href='{url}'>Click here to set your password</a></p><p>Link expires in 24h.</p>")

def _send_rejection(email, name, reason):
    return _send_email(email, "APEX — Access Request Update",
                        f"<p>Hi {name}, your request was not approved. Reason: {reason}</p>")

def _send_deletion(email, name):
    return _send_email(email, "APEX — Account Deleted",
                        f"<p>Hi {name},</p><p>Your APEX account has been permanently deleted by an administrator. "
                        f"You no longer have access to sign in. Contact an admin if you believe this was a mistake.</p>")

def _set_password_url(token):
    return f"{request.host_url.rstrip('/')}/auth/set-password/{token}" if token else None

def _user_dict(u):
    return {
        "id": u.id, "email": u.email, "full_name": getattr(u, "full_name", getattr(u, "name", "")),
        "department": getattr(u, "department", ""), "role": u.role, "status": u.status,
        "team": getattr(u, "team", ""),
        "approved_by": getattr(u, "approved_by", None), "has_password": getattr(u, "has_password", False),
        "created_at": getattr(u, "created_at", None), "approved_at": getattr(u, "approved_at", None),
    }

def _fmt_ts(ts):
    if not ts:
        return ""
    import datetime
    try:
        from zoneinfo import ZoneInfo
        return datetime.datetime.fromtimestamp(float(ts), tz=ZoneInfo("Asia/Kolkata")).strftime("%d %b %Y, %H:%M")
    except Exception:
        return str(ts)

def _actor():
    email, _ = current_identity()
    return email or session.get("user", "admin")

# ── Root ──────────────────────────────────────────────────────────────────────
# No admin UI page exists yet — this is a pure JSON/API blueprint for now.
# Once a portal is built, swap this for `return render_template("admin/index.html")`.
@admin_route("/")
def index():
    return jsonify({"status": "ok", "message": "APEX admin API — no UI mounted yet."})

# ── Users ─────────────────────────────────────────────────────────────────────
@admin_route("/users")
def api_users():
    users = rbac.get_all_users(status=request.args.get("status", ""))
    return jsonify({"users": [_user_dict(u) for u in users]})

@admin_route("/users/pending")
def api_pending():
    result = []
    for u in rbac.get_all_users(status="pending"):
        d = _user_dict(u)
        d["requested_brands"] = rbac.get_requested_brands(u.id)
        result.append(d)
    return jsonify({"users": result})

@admin_route("/users/<int:user_id>")
def api_user_detail(user_id):
    user, err = _require_user(user_id)
    if err:
        return err
    d = _user_dict(user)
    d["permissions"] = rbac.get_user_permissions(user_id)
    return jsonify(d)

@admin_route("/users/<int:user_id>/approve", methods=["POST"])
def api_approve(user_id):
    body = request.get_json() or {}
    user_before, err = _require_user(user_id)
    if err:
        return err
    ok, msg, token = rbac.approve_user(user_id, _actor(), body.get("permissions", []))
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    # Self-registered users already set a password at signup — approving them
    # just unlocks login, no need to send a "set password" link. Only users
    # created directly by an admin (no password yet) need that email.
    if user_before.has_password:
        _send_email(user_before.email, "APEX — Access Approved",
                     f"<p>Hi {user_before.name},</p>"
                     f"<p>Your APEX access request has been approved. You can now sign in with the password you set at registration.</p>")
        return jsonify({"success": True, "message": msg})
    url = _set_password_url(token)
    if url:
        _send_set_password(user_before.email, user_before.name, url)
    return jsonify({"success": True, "message": msg, "set_password_url": url})

@admin_route("/users/<int:user_id>/reject", methods=["POST"])
def api_reject(user_id):
    body = request.get_json() or {}
    user, _err = _require_user(user_id)
    ok, msg = rbac.reject_user(user_id, _actor(), body.get("reason", ""))
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    if user:
        _send_rejection(user.email, user.name, body.get("reason", ""))
    return jsonify({"success": True, "message": msg})

@admin_route("/users/<int:user_id>/deactivate", methods=["POST"])
def api_deactivate(user_id):
    user, err = _require_user(user_id)
    if err:
        return err
    if user.email == ROOT_ADMIN_EMAIL:
        return jsonify({"success": False, "error": "Cannot deactivate root admin"}), 400
    return jsonify({"success": rbac.set_user_status(user_id, "inactive", _actor())})

@admin_route("/users/<int:user_id>/activate", methods=["POST"])
def api_activate(user_id):
    """Re-enable a deactivated account (inactive -> active). Pending/rejected users go through approve."""
    user, err = _require_user(user_id)
    if err:
        return err
    if user.status != "inactive":
        return jsonify({"success": False, "error": f"User is {user.status}, not inactive"}), 400
    return jsonify({"success": rbac.set_user_status(user_id, "active", _actor())})

@admin_route("/users/<int:user_id>", methods=["DELETE"])
def api_delete_user(user_id):
    user, err = _require_user(user_id)
    if err:
        return err
    if user.email == ROOT_ADMIN_EMAIL:
        return jsonify({"success": False, "error": "Cannot delete root admin"}), 400
    actor = _actor()
    if user.email == actor:
        return jsonify({"success": False, "error": "Cannot delete your own account"}), 400
    ok, msg = rbac.delete_user(user_id, actor)
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    _send_deletion(user.email, user.name)
    return jsonify({"success": True, "message": msg})

@admin_route("/users/<int:user_id>/role", methods=["POST"])
def api_change_role(user_id):
    role = (request.get_json() or {}).get("role", "")
    if role not in VALID_ROLES:
        return jsonify({"success": False, "error": "Invalid role"}), 400
    user, err = _require_user(user_id)
    if err:
        return err
    if user.email == ROOT_ADMIN_EMAIL:
        return jsonify({"success": False, "error": "Cannot change root admin role"}), 400
    ok = rbac.set_user_role(user_id, role, _actor())
    return jsonify({"success": ok, "message": f"Role changed to {role}" if ok else "Failed"})

@admin_route("/users/<int:user_id>/team", methods=["POST"])
def api_change_team(user_id):
    team = (request.get_json() or {}).get("team", "")
    if not isinstance(team, str) or len(team.strip()) > rbac.TEAM_MAX_LEN:
        return jsonify({"success": False, "error": f"Team must be text, at most {rbac.TEAM_MAX_LEN} characters"}), 400
    _user, err = _require_user(user_id)
    if err:
        return err
    # reuse the existing spelling ("credit" -> "Credit") so the team list doesn't fork
    from services import agents
    known = {t.lower(): t for t in [*rbac.get_all_teams(), *agents.configured_teams()]}
    team = ", ".join(known.get(t.lower(), t) for t in rbac.user_teams(team))   # "Credit, Warehouse" allowed
    ok = rbac.set_user_team(user_id, team, _actor())
    team = rbac.get_user_by_id(user_id).team if ok else team
    return jsonify({"success": ok, "team": team,
                    "message": (f"Team set to {team}" if team else "Team cleared") if ok else "Failed"})

@admin_route("/teams")
def api_teams():
    """Teams to offer in the Admin page's picker: those used by agents plus any already assigned."""
    from services import agents
    return jsonify({"teams": sorted(set(agents.configured_teams()) | set(rbac.get_all_teams()), key=str.lower)})

@admin_route("/users/<int:user_id>/resend-setup", methods=["POST"])
def api_resend_setup(user_id):
    ok, msg, token = rbac.resend_set_password_token(user_id, _actor())
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    user, _err = _require_user(user_id)
    if user:
        _send_set_password(user.email, user.name, _set_password_url(token))
    return jsonify({"success": True, "message": f"Setup email resent to {user.email if user else user_id}"})

@admin_route("/users/create", methods=["POST"])
def api_create_user():
    body = request.get_json() or {}
    email = (body.get("email") or "").strip().lower()
    name = (body.get("full_name") or "").strip()
    role = body.get("role", "employee")
    if not name or not email:
        return jsonify({"success": False, "error": "Name and email required"}), 400
    if role not in VALID_ROLES:
        return jsonify({"success": False, "error": "Invalid role"}), 400
    ok, msg, token = rbac.create_user_by_admin(email=email, full_name=name,
                                                department=body.get("department", "").strip(),
                                                role=role, admin_email=_actor())
    if not ok:
        return jsonify({"success": False, "error": msg}), 400
    url = _set_password_url(token)
    if url:
        _send_set_password(email, name, url)
    return jsonify({"success": True, "message": msg, "set_password_url": url})

# ── Permissions ────────────────────────────────────────────────────────────────
@admin_route("/users/<int:user_id>/permissions", methods=["GET"])
def api_get_permissions(user_id):
    user, err = _require_user(user_id)
    if err:
        return err
    return jsonify({"permissions": rbac.get_user_permissions(user_id),
                     "effective": rbac.get_user_effective_permissions(user.email)})

@admin_route("/users/<int:user_id>/permissions", methods=["POST"])
def api_assign_permissions(user_id):
    perms = (request.get_json() or {}).get("permissions", [])
    count = rbac.assign_permissions(user_id, perms, _actor())
    return jsonify({"success": True, "assigned": count, "permissions": perms})

@admin_route("/users/<int:user_id>/permissions/<path:perm_name>", methods=["DELETE"])
def api_revoke_permission(user_id, perm_name):
    if not rbac.revoke_permission(user_id, perm_name, _actor()):
        return jsonify({"error": "Permission not found"}), 404
    return jsonify({"success": True, "revoked": perm_name})

@admin_route("/permissions")
def api_permissions():
    return jsonify({"permissions": [{"name": n, "module": m, "action": a, "description": ""}
                                     for n, m, a in rbac.DEFAULT_PERMISSIONS]})

# ── Audit ─────────────────────────────────────────────────────────────────────
@admin_route("/audit")
def api_audit():
    limit = min(int(request.args.get("limit", 100)), 500)
    logs = [{"action": r.get("action"), "performed_by": r.get("actor_email"),
             "target_user": r.get("target_email"), "details": r.get("detail"),
             "created_at": r.get("created_at")} for r in rbac.get_audit_log(limit=limit)]
    return jsonify({"logs": logs})

# ── Health ────────────────────────────────────────────────────────────────────
@admin_route("/system/health")
def api_system_health():
    import extensions as ext
    try:
        all_users = rbac.get_all_users()
        rbac_stats = {
            "total_users": len(all_users),
            "active_users": sum(1 for u in all_users if u.status == "active"),
            "pending_users": sum(1 for u in all_users if u.status == "pending"),
            "admin_count": sum(1 for u in all_users if u.role == "admin"),
        }
    except Exception as e:
        rbac_stats = {"error": str(e)}
    return jsonify({
        "status": "ok", "rbac": rbac_stats,
        "checks": {
            "redis": "ok" if (ext.redis_client and ext.redis_client.enabled) else "fallback",
            "sap_hana": "configured" if os.getenv("HANA_HOST") else "not_configured",
        },
        "smtp": {"host": os.getenv("SMTP_HOST", ""), "configured": bool(os.getenv("SMTP_HOST"))},
        "timestamp": time.time(),
    })

@admin_route("/system/test-email", methods=["POST"])
def api_test_email():
    to = (request.get_json() or {}).get("to") or session.get("user", "")
    if not to:
        return jsonify({"success": False, "error": "No recipient"}), 400
    ok = _send_email(to, "[Apex] SMTP test", "<p>SMTP is working correctly.</p>")
    return jsonify({"success": ok, "sent_to": to, "smtp_host": os.getenv("SMTP_HOST", "not set")})

# ── Brands ────────────────────────────────────────────────────────────────────
@admin_route("/users/<int:user_id>/brands", methods=["GET"])
def api_get_brands(user_id):
    user, err = _require_user(user_id)
    if err:
        return err
    return jsonify({"assigned": rbac.get_user_brands(user_id), "requested": rbac.get_requested_brands(user_id)})

@admin_route("/users/<int:user_id>/brands", methods=["POST"])
def api_assign_brands(user_id):
    brands = (request.get_json() or {}).get("brands", [])
    rbac.assign_brands(user_id, brands, _actor())
    return jsonify({"success": True, "assigned": brands})

# ── Page / agent access (Admin → All Users → Access) — services/page_access.py ─────
def _access_summary(user, agent_list):
    """all = the role opens every PAGE (+ Sales all brands). Agents are separate (2026-11-26):
    role_agents come from the role (agent full_access_roles), team_agents from the team, and
    agent:<id> items are per-user grants (Agent access) — for any role, incl. all-page roles."""
    from services import agents, page_access
    enabled = [a for a in agent_list if a["enabled"]]
    return {"all": user.role in page_access.ALL_ACCESS_ROLES,
            "items": page_access.granted_items(user.id),
            "role_agents": [a["id"] for a in enabled if agents.via_role(a, user.role)],
            "team_agents": [a["id"] for a in enabled if agents.via_team(a, user)]}

@admin_route("/access/options")
def api_access_options():
    """What the Access dropdown offers: sales modes, tool pages, agents."""
    from services import agents, page_access
    return jsonify({
        "sales_modes": [{"id": k, "label": v} for k, v in page_access.SALES_MODES.items()],
        "pages": [{"id": k, "label": v} for k, v in page_access.PAGES.items()],
        "agents": [{"id": a["id"], "name": a["name"], "teams": a["teams"], "enabled": a["enabled"],
                    "full_access_roles": a["full_access_roles"]}
                   for a in agents.all_agents()],
        "all_access_roles": sorted(page_access.ALL_ACCESS_ROLES),
    })

@admin_route("/access/users")
def api_access_users():
    """{user_id: access summary} for the All Users table."""
    from services import agents
    agent_list = agents.all_agents()
    return jsonify({"access": {str(u.id): _access_summary(u, agent_list) for u in rbac.get_all_users()}})

@admin_route("/users/<int:user_id>/access", methods=["POST"])
def api_set_access(user_id):
    """Replace a user's page/agent grants. Body: {items: [...], brands?: [...] (only with sales:brands)}."""
    from services import agents, page_access
    user, err = _require_user(user_id)
    if err:
        return err
    body = request.get_json() or {}
    items = body.get("items")
    if not isinstance(items, list):
        return jsonify({"success": False, "error": "items must be a list"}), 400
    saved = page_access.set_items(user_id, items, _actor())
    if "brands" in body and isinstance(body["brands"], list):
        brands = sorted({str(b).strip() for b in body["brands"] if str(b).strip()})
        rbac.assign_brands(user_id, brands, _actor())
    return jsonify({"success": True, "access": _access_summary(rbac.get_user_by_id(user_id), agents.all_agents()),
                    "brands": rbac.get_user_brands(user_id)})

@admin_route("/brand-catalog")
def api_brand_catalog():
    """[{code, name}] for the Assigned-brands picker."""
    from services import sap_sales_query as ssq
    cat = ssq.brand_catalog()
    return jsonify({"brands": sorted(({"code": c, "name": n} for c, n in cat.items() if c),
                                     key=lambda b: (str(b["name"]).lower(), b["code"]))})

@admin_route("/notifications/count")
def api_notifications_count():
    return jsonify({"unread_count": len(rbac.get_all_users(status="pending"))})

# ── Request logs (which DGX served whom) — REQUEST_LOG_VIEWERS only ──────────
def _request_log_viewer():
    from services import request_log
    email, _ = current_identity()
    if not request_log.can_view(email):
        return None, (jsonify({"error": "Not allowed"}), 403)
    return request_log, None

@admin_route("/request-logs")
def api_request_logs():
    request_log, err = _request_log_viewer()
    if err:
        return err
    hours = min(max(request.args.get("hours", 24, type=float), 0.1), 24 * 30)
    return jsonify(request_log.query(
        since=time.time() - hours * 3600,
        email=request.args.get("email") or None,
        machine=request.args.get("machine") or None,
        status=request.args.get("status") or None,
        limit=min(request.args.get("limit", 200, type=int), 1000)))

@admin_route("/request-logs/health")
def api_request_logs_health():
    request_log, err = _request_log_viewer()
    if err:
        return err
    return jsonify({"services": request_log.health(), "timestamp": time.time()})
