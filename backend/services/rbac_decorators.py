"""RBAC decorators for Flask route protection."""
from __future__ import annotations

import functools
from typing import Callable

from flask import jsonify, redirect, request, session, url_for


def _trusted_header_identity() -> tuple[str, str]:
    """Trusted-header auth bridge for requests proxied by the Next.js server.

    The real login flow authenticates via NextAuth (CredentialsProvider →
    /auth/verify-password), which never establishes a Flask session cookie.
    Next.js API routes (e.g. app/api/admin/[...path]/route.js) instead call
    getServerSession() themselves and forward X-User-Email/X-User-Role
    headers — trusted only when the request originates from the same host
    (Next's own server process), never from an arbitrary remote client. This
    mirrors the existing pattern in assistant.py::_get_user_email and
    file_hub.py::_get_email.
    """
    if request.remote_addr not in ("127.0.0.1", "::1"):
        return "", ""
    email = request.headers.get("X-User-Email", "").strip()
    if not email or "@" not in email:
        return "", ""
    role = request.headers.get("X-User-Role", "").strip()
    return email, role


def current_identity() -> tuple[str, str]:
    """Resolve (email, role) from the Flask session, falling back to the
    trusted-header bridge above. Use this instead of reading `session`
    directly wherever a route must work for both the legacy session-based
    login and the NextAuth-proxied flow."""
    if "user" in session and session.get("user_type") in ("authenticated", "guest"):
        return session.get("user", ""), session.get("sales_role", "")
    return _trusted_header_identity()


def login_required(f: Callable) -> Callable:
    """Redirect to login if user is not authenticated."""
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        email, _ = current_identity()
        if not email:
            if request.is_json or request.path.startswith("/api") or request.path.startswith("/admin/api"):
                return jsonify({"error": "Authentication required"}), 401
            return redirect(url_for("auth.login"))
        return f(*args, **kwargs)
    return wrapper


def require_permission(permission_name: str) -> Callable:
    """Decorator that checks a specific permission.

    Admin: always allowed.
    Manager: allowed for all non-admin_panel permissions.
    Employee: only if explicitly assigned.
    """
    def decorator(f: Callable) -> Callable:
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            user_email, _ = current_identity()
            if not user_email:
                if request.is_json or "/api" in request.path:
                    return jsonify({"error": "Authentication required"}), 401
                return redirect(url_for("auth.login"))

            from services.rbac_service import has_permission
            if not has_permission(user_email, permission_name):
                return jsonify({"error": f"Permission denied: {permission_name}"}), 403

            return f(*args, **kwargs)
        return wrapper
    return decorator


def require_role(*roles: str) -> Callable:
    """Decorator that checks user role (e.g. 'admin', 'manager')."""
    def decorator(f: Callable) -> Callable:
        @functools.wraps(f)
        def wrapper(*args, **kwargs):
            _, user_role = current_identity()
            if user_role not in roles:
                return jsonify({"error": f"Requires role: {', '.join(roles)}"}), 403
            return f(*args, **kwargs)
        return wrapper
    return decorator


def admin_required(f: Callable) -> Callable:
    """Shorthand for @require_role('admin', 'developer', 'tester').

    developer/tester are granted full admin-panel access too — for now,
    testers need to be able to exercise every admin function while testing.
    """
    @functools.wraps(f)
    def wrapper(*args, **kwargs):
        _, role = current_identity()
        if role not in ("admin", "developer", "tester"):
            return jsonify({"error": "Admin access required"}), 403
        return f(*args, **kwargs)
    return wrapper
