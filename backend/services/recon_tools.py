"""Recon Agent (BOS vendor statement reconciliation) tools — registered into agent_tools on import.

The tools live in the separate Recon API (~/recon_agent_test/bos_recon_agent, port 8600):
    GET  /agent-config        tool specs (OpenAI format) + system prompt
    POST /tools/{name}        {"user": <APEX user's name>, "arguments": {...}}
    POST /upload              multipart 'files' -> its input/ folder
Every figure is computed there; this module only forwards. The `user` always comes
from the logged-in APEX account (ctx["email"] -> rbac name), never from the model,
because the Recon API lets only the person who ran a recon approve its mails.

If the Recon API is down when the backend starts, no recon tools are registered and
the agent is skipped by the engine; start the API and restart the backend.

Mails go through Apex's own Approvals page and SMTP (services/agent_actions.py): after a
successful run_reconciliation, each PENDING Recon API mail of that recon becomes one Apex
approval item (HTML body; the summary mail carries the Excel report). The same happens after
run_hp_aspen_recon (HP ASPEN daily stock recon: one summary mail with its Excel report) and
run_hp_sap_recon (same, live from SAP HANA read-only, no upload). Approve & send / Reject
in Apex are mirrored to the Recon API, so both show the same status and n8n never sends it again.
"""
from __future__ import annotations

import html
import logging
import os
import re

import requests

from services import agent_actions, agent_store
from services.agent_tools import ToolError, tool

logger = logging.getLogger("apex.recon_tools")

RECON_API_URL = os.getenv("RECON_API_URL", "http://127.0.0.1:8601").rstrip("/")   # PRODUCTION Recon API
REPORT_LINK = "/recon-api/recons/{recon_id}/report"      # Next.js -> backend /agents/recon/reports/<id> (login + agent access)
# Shared secret: the Recon API refuses every request without it (api.key in its config/vendors.yaml).
RECON_API_KEY = os.getenv("RECON_API_KEY", "")
_HEADERS = {"X-API-Key": RECON_API_KEY}
_TIMEOUT = 300                                           # a full recon of ~7k lines takes seconds
AGENT_ID = "recon"
APPROVALS_PAGE = "/dashboard/approvals"
# TEST MODE = mail.test_redirect_to in the Recon API config (GET /mail-settings): while it is set,
# every mail goes ONLY to that one address. Read on every queueing, never hard-coded here.
_ONE_ADDRESS = re.compile(r"^[A-Za-z0-9._%+'\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+$")

# Extra guidance appended to a tool's description (the model skipped list_vendors and named
# vendors that do not exist).
_EXTRA_DESC = {"list_vendors": " Call this BEFORE asking the user which vendor; name only vendors it returns."}

# Tools that change state in the Recon API's own approval queue (nothing is sent by them;
# n8n sends approved mails). Everything else only reads or computes.
_PROPOSE = {"draft_mail", "approve_mail", "reject_mail"}
# Tools whose run creates a recon with PENDING mails -> mirrored into Apex Approvals right after.
_QUEUES_MAILS = {"run_reconciliation", "run_hp_aspen_recon", "run_hp_sap_recon", "run_sap_stock_recon"}


def _user_name(email: str) -> str:
    import services.rbac_service as rbac
    user = rbac.get_user(email or "")
    if user is None or user.status != "active":
        raise ToolError("unknown or inactive user")
    return (user.name or "").strip() or user.email.split("@")[0]


def _find_recon_id(res):
    if not isinstance(res, dict):
        return None
    if res.get("recon_id"):
        return res["recon_id"]
    return next((v["recon_id"] for v in res.values() if isinstance(v, dict) and v.get("recon_id")), None)


def _inr(x: float) -> str:
    """Rs with Indian digit grouping, e.g. 18969277430.7 -> 'Rs 18,96,92,77,430.70'."""
    sign, x = ("-" if x < 0 else ""), abs(x)
    whole, frac = f"{x:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    while len(head) > 2:
        tail, head = head[-2:] + "," + tail, head[:-2]
    return f"{sign}Rs {head + ',' + tail if head else tail}.{frac}"


_MONEY_KEY = ("amount", "difference", "balance")


def _money_as_text(obj, key=""):
    """Give the model amounts as finished Rs strings, so it copies them instead of
    regrouping digits itself (it got the Indian grouping wrong in testing)."""
    if isinstance(obj, dict):
        return {k: _money_as_text(v, str(k).lower()) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_money_as_text(v, key) for v in obj]
    if isinstance(obj, float) and any(m in key for m in _MONEY_KEY):
        return _inr(obj)
    return obj


# ── Recon mails -> Apex Approvals ────────────────────────────────────────────
def _inline(text: str) -> str:
    t = html.escape(text.strip())
    t = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)
    t = re.sub(r"`([^`]+)`", r"\1", t)
    return t.replace("-&gt;", "&rarr;")


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def to_html(text: str) -> str:
    """Plain/markdown-ish mail text -> simple HTML (headings, bullets, bold, pipe tables)."""
    out, para, items, rows = [], [], [], []

    def flush():
        if para:
            out.append("<p>" + "<br>".join(_inline(p) for p in para) + "</p>"); para.clear()
        if items:
            out.append("<ul>" + "".join(f"<li>{_inline(i)}</li>" for i in items) + "</ul>"); items.clear()
        if rows:
            head, body = rows[0], rows[1:]
            td = 'style="border:1px solid #d0d5dd;padding:4px 8px"'
            out.append('<table style="border-collapse:collapse">'
                       + "<tr>" + "".join(f"<th {td}>{_inline(c)}</th>" for c in head) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td {td}>{_inline(c)}</td>" for c in r) + "</tr>" for r in body)
                       + "</table>"); rows.clear()

    for line in (text or "").splitlines():
        st = line.strip()
        if st.startswith("|") and st.endswith("|"):
            if para or items:
                flush()
            if not re.fullmatch(r"\|[\s:|-]+\|", st):          # skip |---|---| separator rows
                rows.append(_cells(st))
            continue
        if rows:
            flush()
        if not st:
            flush()
        elif st.startswith("#"):
            flush(); out.append(f"<h3>{_inline(st.lstrip('#'))}</h3>")
        elif re.match(r"^[-*•]\s+", st):
            if para:
                flush()
            items.append(re.sub(r"^[-*•]\s+", "", st))
        else:
            if items:
                flush()
            para.append(st)
    flush()
    return '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#1f2937">' + "".join(out) + "</div>"


def to_plain(text: str) -> str:
    """Same text without markdown marks (for the text part and the Approvals page)."""
    lines = []
    for line in (text or "").splitlines():
        st = line.strip()
        if st.startswith("|") and st.endswith("|"):
            if re.fullmatch(r"\|[\s:|-]+\|", st):
                continue
            line = "   ".join(_cells(st))
        line = re.sub(r"^\s*#+\s*", "", line).replace("**", "").replace("`", "")
        lines.append(line)
    return "\n".join(lines)


def _api(method, path, **kw):
    r = requests.request(method, f"{RECON_API_URL}{path}", timeout=kw.pop("timeout", 30), headers=_HEADERS, **kw)
    r.raise_for_status()
    return r


def _test_mode() -> str | None:
    """The Recon API's test_redirect_to (None = test mode off). Raises if it can't be read or is not
    one plain address — then nothing is queued, rather than guessing a recipient."""
    redirect = (_api("GET", "/mail-settings").json().get("test_redirect_to") or "").strip()
    if redirect and ("CHANGE-ME" in redirect or not _ONE_ADDRESS.match(redirect)):
        raise RuntimeError(f"test_redirect_to is not one valid address: {redirect!r}")
    return redirect or None


def _snapshot_report(recon_id: str) -> dict:
    """Copy the recon's Excel report into Apex's attachment folder now (the Recon API reuses
    the same file name for every run of a vendor/date, so it must not be fetched at send time)."""
    r = _api("GET", f"/recons/{recon_id}/report", timeout=120)
    m = re.search(r'filename="?([^";]+)"?', r.headers.get("content-disposition", ""))
    filename = (m.group(1) if m else f"{recon_id}.xlsx").strip()
    os.makedirs(agent_actions.ATTACH_DIR, exist_ok=True)
    path = os.path.join(agent_actions.ATTACH_DIR, re.sub(r"[^\w.\-]", "_", recon_id) + ".xlsx")
    with open(path, "wb") as f:
        f.write(r.content)
    return {"path": path, "filename": filename}


def queue_in_apex(recon_id: str, ctx: dict) -> int:
    """One Apex approval item per PENDING Recon API mail of this recon. Returns how many of
    this recon's mails are waiting in Apex Approvals."""
    mails = _api("GET", "/approvals", params={"status": "PENDING", "recon_id": recon_id}).json()
    existing = {it["payload"].get("recon_mail_id"): it for it in agent_store.list_approvals(agent_id=AGENT_ID, limit=1000)}
    redirect = _test_mode()
    report = None
    for m in mails:
        if m["mail_id"] in existing:
            continue
        to = [redirect] if redirect else [m.get("to_email") or ""]
        if not redirect and ("CHANGE-ME" in to[0] or "@" not in to[0]):
            logger.warning("[ReconTools] mail %s has no real recipient (%s) — not queued", m["mail_id"], to[0])
            continue
        body = to_plain(m["body"])
        payload = {"to": to, "subject": m["subject"], "body": body, "html": to_html(m["body"]),
                   "recon_id": recon_id, "recon_mail_id": m["mail_id"]}
        if m.get("attach_report"):
            report = report or _snapshot_report(recon_id)
            payload["attachments"] = [report]
            payload["body"] = body + f"\n\n📎 Attached: {report['filename']}"
        existing[m["mail_id"]] = {"id": agent_store.add_approval(
            AGENT_ID, ctx.get("run_id"), ctx["email"], "email", f"Email: {m['subject']}", payload), "status": "pending"}
    return sum(1 for m in mails if (existing.get(m["mail_id"]) or {}).get("status") == "pending")


def _can_decide(approval: dict, email: str) -> bool:
    """The Recon API lets only the person who ran the recon approve/reject its mails."""
    if not (approval.get("payload") or {}).get("recon_mail_id"):
        return True
    return (email or "").lower() == (approval.get("requested_by") or "").lower()


def _after_decision(approval: dict, decision: str, by: str, status: str, result):
    """Mirror Apex's decision in the Recon API (approve -> approve + sent; reject -> reject)."""
    p = approval.get("payload") or {}
    mid = p.get("recon_mail_id")
    if not mid:
        return
    note = ""
    try:
        name = _user_name(by)
        if decision == "reject":
            _api("POST", f"/approvals/{mid}/reject", json={"approver": name, "comment": "Rejected in Apex Approvals"})
            return
        if status != "sent":
            note = " · Recon API left PENDING (mail was not sent)"
        else:
            _api("POST", f"/approvals/{mid}/approve", json={"approver": name, "to_email": (p.get("to") or [""])[0],
                                                             "comment": "Approved and sent from Apex Approvals"})
            _api("POST", f"/outbox/{mid}/sent")
            note = " · Recon API: SENT"
    except Exception as exc:
        logger.exception("[ReconTools] could not update Recon API for mail %s", mid)
        note = f" · Recon API NOT updated ({type(exc).__name__}) — check it before n8n runs"
    if note:
        agent_store.set_approval_result(approval["id"], status, f"{result or ''}{note}")


# HP stock recon: live SAP is the default. The Excel/.dat tool only when the user's own message mentions an
# upload / Excel / ASPEN file - decided by code, because the model picked the Excel tool for "HP stock recon"
# and showed the old 26.09 file as "today's" recon.
_WANTS_FILE_RE = re.compile(r"\b(?:aspen\s+files?|excel|xlsx?|files?|upload\w*|workbook|sheets?|dat|pos_\w*|inv_\w*)\b",
                            re.IGNORECASE)


def _today_ist():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Asia/Kolkata")).date()


def _hp_notes(name, res):
    """Plain notes the model must say first: old Excel shown as a recon, or today's (unfinished) day."""
    from datetime import datetime
    try:
        day = datetime.strptime(str(res.get("date")), "%d.%m.%Y").date()
    except (TypeError, ValueError):
        return
    today = _today_ist()
    if name == "run_hp_aspen_recon" and (today - day).days > 2:
        res["note"] = (f"This is from the uploaded HP Excel for {res['date']}, NOT live data. For live data from "
                       f"SAP ask e.g. 'HP stock recon for yesterday' or give a date.")
    elif name in ("run_hp_sap_recon", "run_sap_stock_recon") and day >= today:
        res["note"] = ("Today is not finished yet: these are SAP figures up to now, so some invoices and "
                       "transfers of today may still be missing. The full-day recon is ready tomorrow.")


_HP_RUNS = {}          # agent run_id -> (tool, result) of the one HP recon in that answer
_HP_RECON = ("run_hp_aspen_recon", "run_hp_sap_recon", "run_sap_stock_recon")   # one stock recon per answer
_SAP_RECON = ("run_hp_sap_recon", "run_sap_stock_recon")


def _make_fn(tool_name):
    def fn(args, ctx):
        name = tool_name
        done = _HP_RUNS.get(ctx.get("run_id")) if ctx.get("run_id") else None
        if done and name in _HP_RECON:            # one HP recon per answer (no second run / second mail)
            return dict(done[1], note_repeat="Already run in this answer - same result, not run again.")
        if done and done[0] in _SAP_RECON and name in ("list_hp_mismatches", "explain_hp_sku"):
            raise ToolError("list_hp_mismatches / explain_hp_sku work on the uploaded HP Excel only. The SAP "
                            "recon result above already lists the mismatch SKUs with their reasons - use those.")
        if name == "run_hp_aspen_recon" and "run_hp_sap_recon" in agent_tools_names() \
                and not _WANTS_FILE_RE.search(ctx.get("prompt") or ""):
            logger.info("[ReconTools] HP recon without an uploaded file -> live SAP (run_hp_sap_recon)")
            name = "run_hp_sap_recon"
            args = {k: v for k, v in (args or {}).items() if k == "date"}
        if name in ("approve_mail", "reject_mail"):
            raise ToolError(f"Recon mails are approved or rejected in Apex Approvals ({APPROVALS_PAGE}), "
                            "not in the chat. Tell the user to open that page.")
        if isinstance(args.get("vendor_code"), str):     # "ASUS (Asus India)" -> "ASUS"
            args = dict(args, vendor_code=args["vendor_code"].split("(")[0].strip())
        # Columns are chosen by the Recon API from the data (v4); the model must never pass its own
        # (it picked the wrong reference column -> 0% matched). Dropped even if an old spec offers it.
        args = {k: v for k, v in args.items() if k != "statement_columns"}
        try:
            r = requests.post(f"{RECON_API_URL}/tools/{name}", timeout=_TIMEOUT, headers=_HEADERS,
                              json={"user": _user_name(ctx["email"]), "arguments": args})
            r.raise_for_status()
            res = r.json()
        except requests.RequestException as exc:
            raise ToolError(f"the Recon API is not reachable ({type(exc).__name__}); tell the user to try later")
        if isinstance(res, dict) and res.get("error"):
            raise ToolError(str(res["error"]))
        recon_id = _find_recon_id(res)
        if recon_id and name in ("run_reconciliation", "get_summary", "run_hp_aspen_recon", *_SAP_RECON):
            res["report_url"] = REPORT_LINK.format(recon_id=recon_id)
            if res.get("total_references"):      # so the model never works out the % itself
                res["match_rate"] = f"{100 * res.get('lines_matched', 0) / res['total_references']:.2f}%"
        if isinstance(res, dict) and isinstance(res.get("reused"), dict) and res["reused"].get("say"):
            res["answer_note"] = res["reused"]["say"]     # same numbers already run today: no new mail
        if isinstance(res, dict) and res.get("beta"):      # non-HP brand, not verified with BOS (Recon API)
            res["answer_prefix"] = str(res["beta"])
        if name in _HP_RECON and isinstance(res, dict):
            res.pop("excel_report", None)    # server file path; the user gets report_url instead
            _hp_notes(name, res)
            if name != tool_name:
                res["source_note"] = "Run live from SAP (no HP Excel was uploaded with this message)."
            if ctx.get("run_id"):
                if len(_HP_RUNS) > 500:
                    _HP_RUNS.clear()
                _HP_RUNS[ctx["run_id"]] = (name, res)
        if name in _QUEUES_MAILS and recon_id:
            try:
                waiting = queue_in_apex(recon_id, ctx)
                res["apex_approvals"] = {"waiting": waiting, "page": APPROVALS_PAGE,
                                         "say": f"{waiting} {'mail is' if waiting == 1 else 'mails are'} waiting in [Approvals]({APPROVALS_PAGE})."}
            except Exception as exc:
                logger.exception("[ReconTools] could not queue recon %s mails in Apex Approvals", recon_id)
                res["apex_approvals"] = {"error": f"mails could not be added to Apex Approvals ({type(exc).__name__})"}
            res.pop("approval", None)        # the Recon API's own note points to its queue, not Apex's
        if name == "list_pending_approvals" and isinstance(res.get("pending"), list):
            # newest recon first, no mail bodies: the engine cuts long results, and with
            # several recons the newest mails were cut off
            res["pending"] = [{k: v for k, v in m.items() if k != "body"} for m in reversed(res["pending"])]
        return _money_as_text(res)
    return fn


def upload(raw_files, email: str | None = None) -> list[str]:
    """Forward chat attachments [(filename, bytes)] to the Recon API's input/ folder.
    user = the logged-in APEX user's name (same name the recon tools send), so the Recon API (v8+)
    can prefer this user's own newest upload for their next recon."""
    files = [("files", (name, data)) for name, data in raw_files]
    data = {"user": _user_name(email)} if email else None
    r = requests.post(f"{RECON_API_URL}/upload", files=files, data=data, timeout=120, headers=_HEADERS)
    r.raise_for_status()
    saved = r.json().get("saved", [])
    # v8: [{"file": .., "detected_as": ..}]; before v8: ["name", ...]
    return [f"{s['file']} ({s.get('detected_as', 'unknown')})" if isinstance(s, dict) else str(s)
            for s in saved]


def agent_tools_names():
    from services import agent_tools
    return set(agent_tools.names())


def _register():
    try:
        cfg = requests.get(f"{RECON_API_URL}/agent-config", timeout=5, headers=_HEADERS).json()
    except Exception as exc:
        logger.error("[ReconTools] Recon API not reachable at %s (%s) — recon tools not registered",
                     RECON_API_URL, exc)
        return
    for spec in cfg.get("tools") or []:
        f = spec.get("function") or {}
        if not f.get("name"):
            continue
        tool(f["name"], f.get("description", "") + _EXTRA_DESC.get(f["name"], ""), f.get("parameters") or {"type": "object", "properties": {}},
             kind="propose" if f["name"] in _PROPOSE else "read")(_make_fn(f["name"]))
    logger.info("[ReconTools] registered %d recon tool(s) from %s", len(cfg.get("tools") or []), RECON_API_URL)


agent_actions.register_hooks(AGENT_ID, can_decide=_can_decide, after=_after_decision)


_register()
