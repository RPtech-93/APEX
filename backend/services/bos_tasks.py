"""BOS Agent guided tasks (2026-12-08, staging): clickable task picker + daily stock recon schedules.

Flow in the UI (frontend agents/[id]/BosTasks.js):
    Task -> Recon -> Stock recon -> brand -> daily time -> confirm
                  -> Vendor ledger recon -> vendor + month -> hands over to the chat (files are uploaded there)

The task tree lives in agents_config.yaml under the recon agent (`guided_tasks`), so new tasks are
added there without code changes. Schedules are stored in data/bos_schedules.db, one row per
user + brand. The agent worker (agent_runner.work_forever) calls tick() every 20 s: a schedule whose
time has come runs the stock recon for the day before (T-1) on the Recon API, then mails the summary
plus the Excel to the schedule's recipients. Mails go only to company addresses (MAIL_DOMAIN).
"""
from __future__ import annotations

import difflib
import logging
import os
import re
import smtplib
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

logger = logging.getLogger("apex")

IST = ZoneInfo("Asia/Kolkata")
DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "bos_schedules.db")
MAIL_DOMAIN = "@rptechindia.com"
EARLIEST = "05:00"          # SAP day T-1 is complete after the 04:00 cutoff (recon hp_sap.cutoff_time)
GRACE_MINUTES = 60          # a missed time (worker restart) still runs within this window
_lock = threading.Lock()
_running: set[str] = set()


# ── storage ─────────────────────────────────────────────────────────────────
def _db():
    c = sqlite3.connect(DB_PATH, timeout=10)
    c.row_factory = sqlite3.Row
    c.execute("""CREATE TABLE IF NOT EXISTS schedules (
        id TEXT PRIMARY KEY, email TEXT NOT NULL, task TEXT NOT NULL, brand_arg TEXT NOT NULL,
        brand_label TEXT NOT NULL, brand_codes TEXT NOT NULL, at TEXT NOT NULL, mail_to TEXT NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
        last_day TEXT, last_status TEXT, last_recon_id TEXT, last_run_at TEXT)""")
    return c


def _row(r) -> dict:
    d = dict(r)
    d["enabled"] = bool(d["enabled"])
    d["mail_to"] = [m for m in d["mail_to"].split(",") if m]
    d["brand_codes"] = [m for m in d["brand_codes"].split(",") if m]
    return d


def list_schedules(email: str) -> list[dict]:
    with _db() as c:
        return [_row(r) for r in c.execute("SELECT * FROM schedules WHERE email=? ORDER BY at, brand_label",
                                           (email.lower(),))]


def _get(sid: str, email: str) -> dict | None:
    with _db() as c:
        r = c.execute("SELECT * FROM schedules WHERE id=? AND email=?", (sid, email.lower())).fetchone()
    return _row(r) if r else None


class TaskError(ValueError):
    """Shown to the user as is."""


def _clean_time(at: str) -> str:
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", at or "")
    if not m or int(m.group(1)) > 23 or int(m.group(2)) > 59:
        raise TaskError("Time must be HH:MM, e.g. 07:30.")
    at = f"{int(m.group(1)):02d}:{m.group(2)}"
    if at < EARLIEST:
        raise TaskError(f"Choose {EARLIEST} or later: SAP closes the previous day's data at 04:00.")
    return at


def _clean_mails(mails, email: str) -> list[str]:
    out = []
    for m in (mails if isinstance(mails, list) else re.split(r"[,;\s]+", str(mails or ""))):
        m = str(m).strip().lower()
        if not m:
            continue
        if not re.fullmatch(r"[a-z0-9._%+\-]+" + re.escape(MAIL_DOMAIN), m):
            raise TaskError(f"{m}: only company addresses ({MAIL_DOMAIN}) can get the recon mail.")
        if m not in out:
            out.append(m)
    return out or [email.lower()]


def create_schedule(email: str, brand: str, at: str, mail_to=None) -> dict:
    b = resolve_brand(brand)
    if b.get("error"):
        raise TaskError(b["error"] + (" Options: " + "; ".join(b["candidates"]) if b.get("candidates") else ""))
    at = _clean_time(at)
    mails = _clean_mails(mail_to, email)
    with _db() as c:
        dup = c.execute("SELECT id FROM schedules WHERE email=? AND brand_label=? AND brand_arg=?",
                        (email.lower(), b["label"], b["arg"])).fetchone()
        if dup:                                     # same brand again = change its time / recipients
            c.execute("UPDATE schedules SET at=?, mail_to=?, enabled=1 WHERE id=?", (at, ",".join(mails), dup["id"]))
            sid = dup["id"]
        else:
            sid = uuid.uuid4().hex[:10]
            c.execute("INSERT INTO schedules (id,email,task,brand_arg,brand_label,brand_codes,at,mail_to,enabled,created_at)"
                      " VALUES (?,?,?,?,?,?,?,?,1,?)",
                      (sid, email.lower(), "stock_recon", b["arg"], b["label"], ",".join(b["codes"]), at,
                       ",".join(mails), datetime.now(tz=IST).isoformat(timespec="seconds")))
    logger.info("[BOS] %s scheduled stock recon %s (%s) at %s -> %s", email, b["label"], b["arg"], at, mails)
    return _get(sid, email)


def update_schedule(sid: str, email: str, enabled=None, at=None, mail_to=None) -> dict:
    s = _get(sid, email)
    if not s:
        raise TaskError("Schedule not found.")
    with _db() as c:
        if enabled is not None:
            c.execute("UPDATE schedules SET enabled=? WHERE id=?", (1 if enabled else 0, sid))
        if at is not None:
            c.execute("UPDATE schedules SET at=? WHERE id=?", (_clean_time(at), sid))
        if mail_to is not None:
            c.execute("UPDATE schedules SET mail_to=? WHERE id=?", (",".join(_clean_mails(mail_to, email)), sid))
    return _get(sid, email)


def delete_schedule(sid: str, email: str) -> bool:
    with _db() as c:
        return c.execute("DELETE FROM schedules WHERE id=? AND email=?", (sid, email.lower())).rowcount > 0


# ── brands (same rules as the Recon API, ~/recon_agent_*/bos_recon_agent/src/hp_sap.resolve_brand) ──
_brand_cache = {"t": 0.0, "rows": []}


def _norm(s) -> str:
    return "".join(ch for ch in str(s or "").upper() if ch.isalnum())


def _t024():
    if time.time() - _brand_cache["t"] > 3600 or not _brand_cache["rows"]:
        from services import hana_readonly
        with hana_readonly.session() as q:
            _brand_cache["rows"] = q("SELECT EKGRP, EKNAM FROM SAPABAP1.T024 WHERE MANDT='900'")
        _brand_cache["t"] = time.time()
    return _brand_cache["rows"]


def resolve_brand(text: str, rows=None) -> dict:
    """-> {"label", "codes", "arg", "related"} or {"error", "candidates"}. `arg` is what the recon tool gets."""
    rows = _t024() if rows is None else rows
    groups, names = {}, {}
    for r in rows:
        code, name = str(r.get("EKGRP") or "").strip().upper(), str(r.get("EKNAM") or "").strip()
        if not code:
            continue
        n = _norm(name) or code
        groups.setdefault(n, []).append(code)
        names.setdefault(n, name.upper() or code)
    t, raw = _norm(text), str(text or "").strip().upper()
    if not t:
        return {"error": "Please write the brand name.", "candidates": []}

    def pick(n):
        rel = sorted(f"{names[m]} ({', '.join(sorted(groups[m]))})" for m in groups
                     if m != n and (m.startswith(n) or (len(n) >= 3 and n in m)))
        return {"label": names[n], "codes": sorted(groups[n]), "arg": names[n], "related": rel}

    code_hit = [n for n, cs in groups.items() if raw in cs]
    if code_hit and t not in groups:
        n = code_hit[0]
        return {"label": names[n] if len(groups[n]) == 1 else f"{names[n]} ({raw})", "codes": [raw], "arg": raw,
                "related": []}
    if t in groups:
        return pick(t)
    starts = sorted({n for n in groups if n.startswith(t)})
    if len(starts) == 1:
        return pick(starts[0])
    close = difflib.get_close_matches(t, list(groups), n=5, cutoff=0.75)
    if len(close) == 1 and not starts:
        return pick(close[0])
    cand = starts or close
    if not cand:
        return {"error": f"No SAP brand matches '{text}'. Check the spelling.", "candidates": []}
    return {"error": f"'{text}' matches more than one brand - pick one.",
            "candidates": [names[n] for n in cand[:10]]}


# ── running a recon ─────────────────────────────────────────────────────────
def _tool_for(s: dict) -> tuple[str, dict]:
    from services import recon_tools
    day = s["_day"]
    if s["brand_label"] == "HP" and "run_hp_sap_recon" in recon_tools.agent_tools_names():
        return "run_hp_sap_recon", {"date": day}          # HP keeps the BOS (ASPEN) layout
    return "run_sap_stock_recon", {"brand": s["brand_arg"], "date": day}


def run_recon(s: dict, day: str | None = None) -> dict:
    """Run the stock recon for `day` (dd.mm.yyyy, default yesterday IST) and mail it. Never raises."""
    from services import recon_tools
    import requests
    day = day or (datetime.now(tz=IST) - timedelta(days=1)).strftime("%d.%m.%Y")
    s = dict(s, _day=day)
    name, args = _tool_for(s)
    status, recon_id, res, err = "FAILED", None, {}, None
    try:
        who = recon_tools._user_name(s["email"])
    except Exception:                                   # rbac not readable: the address is enough
        who = s["email"]
    try:
        r = requests.post(f"{recon_tools.RECON_API_URL}/tools/{name}", timeout=900, headers=recon_tools._HEADERS,
                          json={"user": who, "arguments": args})
        r.raise_for_status()
        res = r.json() or {}
        if res.get("error"):
            err = str(res["error"])
        else:
            recon_id = (res.get("approval") or {}).get("recon_id") or recon_tools._find_recon_id(res)
            status = "TALLY" if not res.get("skus_with_delta") else f"{res['skus_with_delta']} SKUs with delta"
    except Exception as exc:
        err = f"Recon API error: {type(exc).__name__}: {str(exc)[:200]}"
    excel = None
    if recon_id:
        try:
            rep = recon_tools._api("GET", f"/recons/{recon_id}/report", timeout=120)
            fn = re.search(r'filename="?([^";]+)', rep.headers.get("content-disposition") or "")
            excel = (fn.group(1) if fn else f"{recon_id}.xlsx", rep.content)
        except Exception as exc:
            logger.warning("[BOS] report %s not fetched: %s", recon_id, exc)
    beta = res.get("beta") or ("" if str(s["brand_label"]).strip().upper() == "HP" else "BETA - not yet verified with BOS")
    subject = (f"{beta} - " if beta else "") + f"{s['brand_label']} Stock Recon {day} - {status}"
    body = _mail_body(s, day, status, res, err)
    mailed = None
    try:
        mailed = _send(s["mail_to"], subject, body, excel)
    except Exception as exc:
        logger.error("[BOS] mail for %s failed: %s", s["id"], exc)
        err = (err + " | " if err else "") + f"mail not sent: {exc}"
    out = {"day": day, "status": status, "recon_id": recon_id, "error": err, "mailed_to": mailed,
           "totals": res.get("totals"), "skus_checked": res.get("skus_checked"),
           "top_mismatches": res.get("top_mismatches"), "report_url":
           (recon_tools.REPORT_LINK.format(recon_id=recon_id) if recon_id else None)}
    if s.get("id"):
        with _db() as c:
            c.execute("UPDATE schedules SET last_status=?, last_recon_id=?, last_run_at=? WHERE id=?",
                      (status if not err else f"{status}: {err[:150]}", recon_id,
                       datetime.now(tz=IST).isoformat(timespec="seconds"), s["id"]))
    logger.info("[BOS] recon %s %s %s -> %s, mail %s, error %s", s.get("id"), s["brand_label"], day, status, mailed, err)
    return out


def _mail_body(s, day, status, res, err) -> str:
    lines = [f"{s['brand_label']} daily stock reconciliation (live from SAP) for {day}", "", f"Result: {status}"]
    if str(s["brand_label"]).strip().upper() != "HP":
        lines = ["BETA - not yet verified with BOS: check these figures before using them.", ""] + lines
    if err:
        lines += ["", f"Problem: {err}", "The recon will run again tomorrow at the same time."]
    t = res.get("totals") or {}
    if t:
        lines += ["", f"SKUs checked: {res.get('skus_checked')}"]
        lines += [f"{k.replace('_', ' ').capitalize()}: {v:,.0f}" if isinstance(v, (int, float)) else f"{k}: {v}"
                  for k, v in t.items()]
    mism = res.get("top_mismatches") or []
    if mism:
        lines += ["", "SKUs with a delta:"]
        for m in mism[:20]:
            if isinstance(m, dict):
                lines.append(f"- {m.get('sku') or m.get('SKU')}: delta {m.get('delta')}"
                             + (f" - {str(m.get('reason'))[:160]}" if m.get("reason") else ""))
    for w in res.get("warnings") or []:
        lines.append(f"Note: {w}")
    lines += ["", "The full report is attached (Excel).",
              f"Scheduled by {s['email']} in Apex BOS Agent, daily at {s['at']} IST. "
              "Change or stop it in Apex -> Agents -> BOS Agent -> Tasks."]
    return "\n".join(lines)


def _send(to: list[str], subject: str, body: str, excel) -> list[str]:
    host = os.getenv("SMTP_HOST", "")
    if not host:
        raise RuntimeError("SMTP is not configured on this server")
    to = [m for m in to if m.lower().endswith(MAIL_DOMAIN)]
    if not to:
        raise RuntimeError("no company address to send to")
    user, password = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
    sender = os.getenv("SMTP_FROM", "admin@rptechindia.com")
    msg = MIMEMultipart("mixed")
    msg.attach(MIMEText(body, "plain", "utf-8"))
    if excel:
        part = MIMEApplication(excel[1], Name=excel[0])
        part["Content-Disposition"] = f'attachment; filename="{excel[0]}"'
        msg.attach(part)
    msg["Subject"], msg["From"], msg["To"] = subject, user or sender, ", ".join(to)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "25")), timeout=30) as smtp:
        if user and password:
            smtp.login(user, password)
        refused = smtp.sendmail(sender, to, msg.as_string())
    return [m for m in to if m not in (refused or {})]


def run_now(sid: str, email: str) -> dict:
    s = _get(sid, email)
    if not s:
        raise TaskError("Schedule not found.")
    return run_recon(s)


# ── scheduler (called by the agent worker every ~20 s) ───────────────────────
def tick(now: datetime | None = None, fire=None):
    """Start every enabled schedule whose time has come today and that has not run today."""
    now = now or datetime.now(tz=IST)
    today = now.date().isoformat()
    hhmm = now.strftime("%H:%M")
    late = (now - timedelta(minutes=GRACE_MINUTES)).strftime("%H:%M")
    with _lock, _db() as c:
        due = [_row(r) for r in c.execute(
            "SELECT * FROM schedules WHERE enabled=1 AND (last_day IS NULL OR last_day<>?) AND at<=? AND at>=?",
            (today, hhmm, late))]
        for s in due:                                     # claim first: one run per schedule per day
            c.execute("UPDATE schedules SET last_day=? WHERE id=?", (today, s["id"]))
    for s in due:
        (fire or _fire)(s)
    return due


def _fire(s: dict):
    if s["id"] in _running:
        return

    def go():
        _running.add(s["id"])
        try:
            run_recon(s)
        except Exception:
            logger.exception("[BOS] scheduled recon %s crashed", s["id"])
        finally:
            _running.discard(s["id"])
    threading.Thread(target=go, name=f"bos-{s['id']}", daemon=True).start()
