"""Carries out an approved action from the Approvals list.

Called ONLY from the Approve button (blueprints/agents.py) after the
pending -> approved switch succeeded, so each item runs at most once.
Agents themselves can only propose (agent_tools.propose_email).
"""
from __future__ import annotations

import html
import logging
import mimetypes
import os
import smtplib
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import services.rbac_service as rbac
from services import agent_store

logger = logging.getLogger("apex.agent_actions")

APPROVER_ROLES = {"admin"}

# Files an email item may attach (payload "attachments": [{"path", "filename"}]). Only files in
# this folder are ever attached, whatever a payload says.
ATTACH_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "agent_attachments")

# Per-agent hooks (e.g. services/recon_tools.py keeps the Recon API in step):
#   can_decide(approval, email) -> bool   may only RESTRICT who decides
#   after(approval, decision, by, status, result)   called after approve/send or reject
_HOOKS: dict[str, dict] = {}


def register_hooks(agent_id, can_decide=None, after=None):
    _HOOKS[agent_id] = {"can_decide": can_decide, "after": after}


def _hook(agent_id, key):
    from services import agent_tools   # noqa: F401 — loads the agent plugins, which register their hooks
    return (_HOOKS.get(agent_id) or {}).get(key)


def _after(approval, decision, by, status, result):
    fn = _hook(approval.get("agent_id"), "after")
    if fn:
        try:
            fn(approval, decision, by, status, result)
        except Exception:
            logger.exception("[Approvals] after-hook failed for %s", approval.get("id"))


def rejected(approval: dict, rejected_by: str):
    """Called by the Reject button after pending -> rejected succeeded."""
    _after(approval, "reject", rejected_by, "rejected", None)


def _named_approvers(agent_id) -> list[str]:
    from services import agents
    agent = agents.get_agent(agent_id or "")
    return agent["approvers"] if agent else []


def approver_agent_ids(email: str) -> list[str]:
    """Agents whose approvers list names this person."""
    from services import agents
    e = (email or "").lower()
    return [a["id"] for a in agents.all_agents() if e and e in a["approvers"]]


def can_decide(approval: dict, email: str) -> bool:
    """An agent with an `approvers` list in agents_config.yaml: ONLY those people (active
    accounts) — not the requester, not admins. Otherwise: the requester, or an admin."""
    if not email:
        return False
    hook = _hook(approval.get("agent_id"), "can_decide")
    if hook and not hook(approval, email):
        return False
    named = _named_approvers(approval.get("agent_id"))
    if named:
        user = rbac.get_user(email)
        return bool(user and user.status == "active" and email.lower() in named)
    if approval["requested_by"].lower() == email.lower():
        return True
    user = rbac.get_user(email)
    return bool(user and user.status == "active" and user.role in APPROVER_ROLES)


def can_see_all(email: str) -> bool:
    user = rbac.get_user(email) if email else None
    return bool(user and user.status == "active" and user.role in APPROVER_ROLES)


def _send_email(p: dict, approved_by: str) -> str:
    host = os.getenv("SMTP_HOST", "")
    if not host:
        raise RuntimeError("SMTP is not configured on this server")
    user, password = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
    sender = os.getenv("SMTP_FROM", "admin@rptechindia.com")
    footer = f"\n\n—\nSent by Apex after approval by {approved_by}."
    if p.get("html") or p.get("attachments"):
        msg = _rich_message(p, footer, approved_by)
    else:
        msg = MIMEText(p["body"] + footer)
    msg["Subject"] = p["subject"]
    msg["From"] = user or sender
    msg["To"] = ", ".join(p["to"])
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "25")), timeout=30) as s:
        if user and password:
            s.login(user, password)
        refused = s.sendmail(sender, p["to"], msg.as_string())
    if refused:
        return f"sent; refused by server for: {', '.join(refused)}"
    return f"sent to {', '.join(p['to'])}"


def _rich_message(p: dict, footer: str, approved_by: str):
    """Text + HTML alternative, plus file attachments from ATTACH_DIR."""
    alt = MIMEMultipart("alternative")
    alt.attach(MIMEText(p["body"] + footer, "plain", "utf-8"))
    if p.get("html"):
        alt.attach(MIMEText(p["html"] + '<p style="color:#888;font-size:12px;margin-top:24px">— Sent by Apex '
                            f'after approval by {html.escape(approved_by)}.</p>', "html", "utf-8"))
    if not p.get("attachments"):
        return alt
    msg = MIMEMultipart("mixed")
    msg.attach(alt)
    root = os.path.realpath(ATTACH_DIR)
    for a in p["attachments"]:
        path = os.path.realpath(str(a.get("path") or ""))
        if os.path.dirname(path) != root or not os.path.isfile(path):
            raise RuntimeError(f"attachment not available: {a.get('filename') or os.path.basename(path)}")
        ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
        with open(path, "rb") as f:
            part = MIMEApplication(f.read(), _subtype=ctype.split("/", 1)[1])
        part.add_header("Content-Disposition", "attachment", filename=a.get("filename") or os.path.basename(path))
        msg.attach(part)
    return msg


_EXECUTORS = {"email": _send_email}


def execute(approval: dict, approved_by: str) -> tuple[str, str]:
    """Run an approved item. Returns (status, result) and stores them."""
    from services import agent_policy
    fn = _EXECUTORS.get(approval["kind"])
    blocked = None
    if approval["kind"] in agent_policy.SEND_KINDS:
        try:   # last check before anything leaves Apex (items queued earlier / edited in the DB)
            agent_policy.check_recipients((approval.get("payload") or {}).get("to") or [], where="execute",
                                          agent_id=approval.get("agent_id"), requested_by=approval.get("requested_by"),
                                          run_id=approval.get("run_id") or "")
        except agent_policy.PolicyError as exc:
            blocked = str(exc)
    if blocked:
        status, result = "failed", blocked
    elif fn is None:
        status, result = "failed", f"no sender for '{approval['kind']}' items is set up yet"
    else:
        try:
            status, result = "sent", fn(approval["payload"], approved_by)
        except Exception as exc:
            logger.exception("[Approvals] %s failed", approval["id"])
            status, result = "failed", f"{type(exc).__name__}: {exc}"[:500]
    agent_store.set_approval_result(approval["id"], status, result)
    logger.info("[Approvals] %s %s by %s: %s", approval["id"], status, approved_by, result)
    _after(approval, "approve", approved_by, status, result)
    return status, result
