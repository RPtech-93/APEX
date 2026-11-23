"""Authentication blueprint — login, signup, logout."""
from __future__ import annotations
import json, logging, os, random, sys, time, uuid
from flask import Blueprint, jsonify, redirect, render_template, request, session, url_for
import extensions as ext
from helpers import _sanitize_sales_key
import services.rbac_service as rbac

logger = logging.getLogger("apex")
auth_bp = Blueprint("auth", __name__)
_REDIS_EXPIRY = int(os.getenv("REDIS_EXPIRY", "86400"))
_DEBUG = os.getenv("FLASK_DEBUG", "false").lower() == "true"

# ── Email ────────────────────────────────────────────────────────────────────
def _smtp_send(to_email, subject, body):
    """Shared SMTP sender — returns False (no-op) if SMTP isn't configured."""
    smtp_host = os.getenv("SMTP_HOST", "")
    if not smtp_host:
        return False
    try:
        import smtplib
        from email.mime.text import MIMEText
        smtp_user = os.getenv("SMTP_USER", "")
        smtp_pass = os.getenv("SMTP_PASS", "")
        from_addr = smtp_user or os.getenv("SMTP_FROM", "admin@rptechindia.com")
        msg = MIMEText(body)
        msg["Subject"] = subject
        msg["From"] = from_addr
        msg["To"] = to_email
        with smtplib.SMTP(smtp_host, int(os.getenv("SMTP_PORT", "25"))) as s:
            if smtp_user and smtp_pass:
                s.login(smtp_user, smtp_pass)
            s.sendmail(os.getenv("SMTP_FROM", "admin@rptechindia.com"), [to_email], msg.as_string())
        return True
    except Exception as e:
        logger.warning("[Email:%s] Failed: %s", subject, e)
        return False

def _send_otp_email(email, otp, purpose="login"):
    return _smtp_send(email, f"APEX OTP — {otp}", f"Your APEX OTP for {purpose}: {otp}\n\nValid for 5 minutes.")

def _send_password_reset_email(email, name, url):
    body = (f"Hi {name or ''},\n\nWe received a request to reset your APEX password.\n\n"
            f"Reset it here: {url}\n\nThis link expires in 24 hours. If you didn't request this, you can ignore this email.")
    return _smtp_send(email, "APEX — Reset Your Password", body)

def _notify_admins_new_signup(email, name, department):
    """Email every active admin when a new self-registration needs approval."""
    try:
        admins = [u for u in rbac.get_all_users(status="active") if u.role == "admin"]
        if not admins:
            return
        base_url = os.getenv("APP_BASE_URL", "").rstrip("/")
        link = f"{base_url}/dashboard/admin" if base_url else "/dashboard/admin"
        body = (f"A new APEX access request is waiting for approval.\n\n"
                f"Name: {name}\nEmail: {email}\nDepartment: {department or '-'}\n\n"
                f"Review and approve/reject it here: {link}")
        for admin in admins:
            _smtp_send(admin.email, "APEX — New Access Request Pending Approval", body)
    except Exception as e:
        logger.warning("[Signup] Admin notify failed: %s", e)

# ── Session / OTP helpers ────────────────────────────────────────────────────
def _start_session(user):
    session.permanent = False
    session.update({
        "user": user.email, "user_type": "authenticated",
        "sales_tenant_id": f"user-{_sanitize_sales_key(user.email)}",
        "sales_workspace_label": user.name or user.email,
        "sales_role": user.role, "user_name": user.name, "user_dept": user.department,
    })
    cached = ext.redis_client.get(user.email)
    if cached:
        try:
            desig = json.loads(cached).get("DESIGNATIONNAME", [])
            if desig:
                session["designation"] = desig[0]
        except Exception:
            pass
    try:
        from services.user_service import start_authenticated_user_bootstrap
        start_authenticated_user_bootstrap(user.email)
    except Exception:
        pass
    try:
        from extensions import conversation_store
        if conversation_store:
            conversation_store.clear(user.email)
    except Exception:
        pass

def _rate_limit(key, wait=60):
    remaining = wait - (time.time() - session.get(key, 0))
    return int(remaining) if remaining > 0 else 0

def _make_otp():
    return str(random.randint(100000, 999999))

def _otp_send(email, otp, purpose, session_key):
    ext.redis_client.set(f"otp:{session_key}:{email}", otp, ex=300)
    ext.redis_client.set(f"otp:{session_key}:{email}:time", str(time.time()), ex=300)
    session[f"{session_key}_otp_last_sent"] = time.time()
    emailed = _send_otp_email(email, otp, purpose)
    if _DEBUG:
        print(f"  [{purpose.upper()} OTP] {email}: {otp}", file=sys.stderr, flush=True)
    return emailed

def _otp_verify(email, otp, session_key):
    key = f"otp:{session_key}:{email}"
    stored, otp_time = ext.redis_client.get(key), ext.redis_client.get(f"{key}:time")
    if not stored:
        return False, "OTP session expired."
    if time.time() - float(otp_time) > 300:
        ext.redis_client.delete(key)
        ext.redis_client.delete(f"{key}:time")
        return False, "OTP expired."
    if otp != stored:
        return False, "Incorrect OTP."
    ext.redis_client.delete(key)
    ext.redis_client.delete(f"{key}:time")
    return True, "OK"

def _issue_otp_response(email, purpose, session_key, rl_key="login_otp_last_sent"):
    """Shared rate-limit + send + JSON-response flow for the *_send-otp routes."""
    if w := _rate_limit(rl_key):
        return jsonify({"success": False, "message": f"Wait {w}s."})
    otp = _make_otp()
    emailed = _otp_send(email, otp, purpose, session_key)
    return jsonify({"success": True, "message": "OTP sent." if emailed else "OTP generated (check terminal)."})

def _get_designation(email):
    """Look up cached designation for a user, if any."""
    try:
        cached = ext.redis_client.get(email)
        if cached:
            desig = json.loads(cached).get("DESIGNATIONNAME", [])
            if desig:
                return desig[0] if isinstance(desig, list) else str(desig)
    except Exception:
        pass
    return ""

# ── Routes ────────────────────────────────────────────────────────────────────
@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if "user" in session and session.get("user_type") in ("authenticated", "guest"):
        return redirect(url_for("home.index"))
    if request.method == "POST":
        if request.form.get("login_type") == "guest":
            t = uuid.uuid4().hex[:10]
            session.update({"user": "guest", "user_type": "guest", "sales_guest_token": t,
                             "sales_tenant_id": f"guest-{t}", "sales_workspace_label": f"Guest {t[:6]}",
                             "sales_role": "guest"})
            return redirect(url_for("home.index"))
        email = request.form.get("email", "").strip().lower()
        ok, msg, user = rbac.authenticate(email, request.form.get("password", ""))
        if not ok:
            return render_template("login.html", error=msg)
        _start_session(user)
        return redirect(url_for("home.index"))
    return render_template("login.html")

@auth_bp.route("/verify-password", methods=["POST"])
def verify_password():
    data = request.get_json() or {}
    ok, msg, user = rbac.authenticate(data.get("email", "").strip().lower(), data.get("password", ""))
    if not ok:
        return jsonify({"success": False, "message": msg})
    return jsonify({
        "success": True, "name": user.name, "email": user.email, "role": user.role,
        "brands": rbac.get_user_brands_by_email(user.email),
        "designation": _get_designation(user.email),
        "team": user.team,
    })

@auth_bp.route("/login/send-otp", methods=["POST"])
def login_send_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    ok, msg, _ = rbac.authenticate(email, data.get("password", ""))
    if not ok:
        return jsonify({"success": False, "message": msg})
    return _issue_otp_response(email, "login", "login")

@auth_bp.route("/login/verify-otp", methods=["POST"])
def login_verify_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    ok, msg = _otp_verify(email, data.get("otp", "").strip(), "login")
    if not ok:
        return jsonify({"success": False, "message": msg})
    user = rbac.get_user(email)
    if not user:
        return jsonify({"success": False, "message": "User not found."})
    _start_session(user)
    return jsonify({"success": True, "message": "Login successful."})

@auth_bp.route("/stack-login/send-otp", methods=["POST"])
def stack_login_send_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    if not email.endswith("@rptechindia.com"):
        return jsonify({"success": False, "message": "Unauthorized domain."})
    return _issue_otp_response(email, "login", "login")

@auth_bp.route("/stack-login/verify-otp", methods=["POST"])
def stack_login_verify_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    ok, msg = _otp_verify(email, data.get("otp", "").strip(), "login")
    if not ok:
        return jsonify({"success": False, "message": msg})
    user = rbac.get_user(email) or (rbac.create_user(email, email.split("@")[0], "", status="active") and rbac.get_user(email))
    if not user:
        return jsonify({"success": False, "message": "User setup failed."})
    _start_session(user)
    return jsonify({"success": True, "message": "Login successful."})

@auth_bp.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("auth.login"))

@auth_bp.route("/signup", methods=["GET"])
def signup():
    return render_template("signup.html")

@auth_bp.route("/signup/send-otp", methods=["POST"])
def signup_send_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    existing = rbac.get_user(email)
    if existing:
        msgs = {"active": "Account exists.", "pending": "Pending approval.", "rejected": "Request rejected."}
        if existing.status in msgs:
            return jsonify({"success": False, "message": msgs[existing.status]})
    return _issue_otp_response(email, "signup", "signup", rl_key="signup_otp_last_sent")

@auth_bp.route("/signup/verify", methods=["POST"])
def signup_verify():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    ok, msg = _otp_verify(email, data.get("otp", "").strip(), "signup")
    if not ok:
        return jsonify({"success": False, "message": msg})
    name = data.get("name", "").strip()
    password = data.get("password", "").strip()
    if not name:
        return jsonify({"success": False, "message": "Name required."})
    if not password or len(password) < 8:
        return jsonify({"success": False, "message": "Password min 8 chars."})
    department = data.get("department", "").strip()
    ok, msg = rbac.create_user(email, name, department, password, status="pending")
    if ok:
        _notify_admins_new_signup(email, name, department)
    return jsonify({"success": ok, "message": msg})

@auth_bp.route("/signup/direct", methods=["POST"])
def signup_direct():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    name = data.get("name", "").strip()
    password = data.get("password", "").strip()
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    if not email.endswith("@rptechindia.com"):
        return jsonify({"success": False, "message": "Unauthorized domain."})
    if not name:
        return jsonify({"success": False, "message": "Name required."})
    if not password or len(password) < 8:
        return jsonify({"success": False, "message": "Password min 8 chars."})
    existing = rbac.get_user(email)
    if existing:
        msgs = {"active": "Account already exists.", "pending": "Pending approval.", "rejected": "Request rejected."}
        return jsonify({"success": False, "message": msgs.get(existing.status, "Account exists.")})
    department = data.get("department", "").strip()
    ok, msg = rbac.create_user(email, name, department, password, status="pending")
    if ok:
        _notify_admins_new_signup(email, name, department)
    return jsonify({"success": ok, "message": msg})

@auth_bp.route("/signup/brands")
def signup_brands():
    from data.master_data import brands_as_options
    return jsonify(brands_as_options())

@auth_bp.route("/set-password/<token>", methods=["GET"])
def set_password_page(token):
    record = rbac.get_user_by_set_password_token(token)
    if not record:
        return jsonify({"valid": False, "message": "Invalid or expired link."})
    expired = time.time() > (record.get("set_password_token_expiry") or 0)
    return jsonify({"valid": not expired, "expired": expired, "name": record.get("name", "")})

@auth_bp.route("/set-password/<token>", methods=["POST"])
def set_password_submit(token):
    data = request.get_json() or {}
    password, confirm = data.get("password", ""), data.get("confirm", "")
    if not password or len(password) < 8:
        return jsonify({"success": False, "message": "Min 8 chars."})
    if password != confirm:
        return jsonify({"success": False, "message": "Passwords don't match."})
    ok, msg = rbac.set_password_via_token(token, password)
    if ok:
        session.clear()
    return jsonify({"success": ok, "message": msg})

@auth_bp.route("/forgot-password", methods=["POST"])
def forgot_password():
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    generic = {"success": True, "message": "If an account exists for that email, a reset link has been sent."}
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    if w := _rate_limit("forgot_pw_last_sent"):
        return jsonify({"success": False, "message": f"Wait {w}s before trying again."})
    session["forgot_pw_last_sent"] = time.time()
    ok, msg, token = rbac.request_password_reset(email)
    if ok and token:
        user = rbac.get_user(email)
        base_url = os.getenv("APP_BASE_URL", "").rstrip("/")
        _send_password_reset_email(email, user.name if user else "", f"{base_url}/reset-password/{token}")
    return jsonify(generic)

@auth_bp.route("/send_otp", methods=["POST"])
def send_otp():
    data = request.get_json() or {}
    email = data.get("email", "").strip()
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    return _issue_otp_response(email, "login", "otp", rl_key="otp_last_sent")

@auth_bp.route("/api/me")
def me():
    email = session.get("user")
    if not email:
        return jsonify({"error": "Not authenticated"}), 401
    user = rbac.get_user(email)
    if not user:
        return jsonify({"email": email, "role": session.get("sales_role", "employee")})
    return jsonify({"email": user.email, "full_name": user.name, "role": user.role,
                     "department": user.department, "status": user.status, "team": user.team})

@auth_bp.route("/api/me/permissions")
def me_permissions():
    email = session.get("user")
    if not email or session.get("user_type") != "authenticated":
        return jsonify({"permissions": [], "role": "guest"})
    return jsonify({"permissions": rbac.get_user_effective_permissions(email),
                     "role": session.get("sales_role", "employee"), "email": email})

@auth_bp.route("/get_kpi")
def get_kpi():
    email = session.get("user")
    if not email or session.get("user_type") != "authenticated":
        return jsonify({})
    try:
        from cells import fetch_cells_data
        from services.user_service import get_jwt_token, get_user_company_data, get_user_where_clause
        data = ext.redis_client.get(f"kpi:{email}")
        if not data:
            if not ext.redis_client.get(email):
                ext.redis_client.set(email, json.dumps(get_user_company_data(email, jwt_token=get_jwt_token(email))), ex=_REDIS_EXPIRY)
            kpi_data = fetch_cells_data(email, external_where=get_user_where_clause(email))
            ext.redis_client.set(f"kpi:{email}", json.dumps(kpi_data), ex=_REDIS_EXPIRY)
            data = json.dumps(kpi_data)
        return jsonify(json.loads(data))
    except Exception as e:
        logger.error("[KPI] %s: %s", email, e)
        return jsonify({})

@auth_bp.route("/get_designations")
def get_designations():
    email = session.get("user")
    if not email:
        return jsonify({"status": "error", "designations": []})
    try:
        user_data = ext.redis_client.get(email)
        if not user_data:
            from services.user_service import get_jwt_token, get_user_company_data
            d = get_user_company_data(email, jwt_token=get_jwt_token(email))
            ext.redis_client.set(email, json.dumps(d), ex=_REDIS_EXPIRY)
            return jsonify({"status": "success", "designations": d.get("DESIGNATIONNAME", [])})
        parsed = json.loads(user_data if isinstance(user_data, str) else user_data.decode())
        return jsonify({"status": "success", "designations": parsed.get("DESIGNATIONNAME", [])})
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)})

@auth_bp.route("/get_source_settings")
def get_source_settings():
    email = session.get("user")
    if not email:
        return jsonify({"dashboard": False})
    try:
        return jsonify(json.loads(ext.redis_client.get(f"src:{email}") or "{}"))
    except Exception:
        return jsonify({"dashboard": False})

@auth_bp.route("/get_user_details")
def get_user_details():
    if not session.get("user") or session.get("user_type") != "authenticated":
        return jsonify({"error": "Unauthorized"}), 401
    email = request.args.get("email")
    if session.get("sales_role") not in ("admin", "developer", "tester") and email != session.get("user"):
        return jsonify({"error": "Forbidden"}), 403
    data = ext.redis_client.get(email)
    if not data:
        return jsonify({"error": "No data"}), 404
    try:
        return jsonify(json.loads(data))
    except Exception:
        return jsonify({"raw": str(data)})

@auth_bp.route("/employee-profile", methods=["POST"])
def employee_profile():
    import requests as req
    data = request.get_json() or {}
    email = data.get("email", "").strip().lower()
    if not email:
        return jsonify({"success": False, "message": "Email required."})
    try:
        res = req.post(
            "https://masters.rptechindia.com/api/ProductAttri/GetPrdAttribute",
            json={"tokan": "rpt", "querytype": "PEUTT13Y14", "search": email, "isactive": "",
                  "id": "1", "id2": "", "id3": "", "todate": "", "frmdate": ""},
            headers={"Content-Type": "application/json"}, timeout=10,
            proxies={"https": "socks5h://127.0.0.1:1080"},
        )
        result = res.json()
        if not result.get("Success"):
            return jsonify({"success": False, "message": "Employee not found."})
        records = result.get("Responsedata", [])
        if not records:
            return jsonify({"success": False, "message": "No profile data."})
        first = records[0]
        return jsonify({
            "success": True,
            "userid": first.get("userid", ""), "username": first.get("username", ""),
            "sapid": first.get("sapid", ""), "company": first.get("company", ""),
            "products": list({r.get("product", "") for r in records if r.get("product")}),
            "branches": list({r.get("branch", "") for r in records if r.get("branch")}),
            "mgrcodes": list({r.get("mgrcode", "") for r in records if r.get("mgrcode")}),
            "raw": records,
        })
    except Exception as e:
        # Login doesn't depend on this (NextAuth treats a failed profile as empty),
        # so answer with a normal JSON failure instead of falling through to a 500.
        # Usual cause: the SOCKS tunnel on 127.0.0.1:1080 to masters.rptechindia.com is down.
        logger.error("[employee-profile] %s: %s", email, e)
        return jsonify({"success": False, "message": "Employee profile service unavailable."}), 503
