"""Who used which Apex section — and the daily usage email.

record(): called from app.after_request; one row per user action (a chat message, a PDF
extraction, a Credit Agent run, an Inventory Hub report ...). Page loads, polling, history
and downloads are not actions and are not recorded. Rows live in data/usage.db (SQLite, WAL).

Daily email: start_scheduler() runs a daemon thread in every gunicorn worker; from
USAGE_REPORT_HOUR (default 09:00 IST) each worker tries to claim yesterday's report in the
`sent` table (INSERT OR IGNORE on the day) and only the worker that claims it sends — so the
mail goes out once, and still goes out later that day if the backend was down at 09:00.
Recipients: USAGE_REPORT_TO (comma separated). Empty = no email (recording still on).

Manual:  venv/bin/python -m services.usage_log preview 2026-11-13      (prints the text report)
         venv/bin/python -m services.usage_log send 2026-11-13 a@x.com  (sends to the given address)
"""
from __future__ import annotations

import html
import logging
import os
import smtplib
import sqlite3
import threading
import time
from collections import defaultdict
from datetime import date, datetime, timedelta
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

logger = logging.getLogger("apex.usage")
_IST = ZoneInfo("Asia/Kolkata")
_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "usage.db")
_KEEP_DAYS = 400
_lock = threading.Lock()
_ready = False

_AGENT_NAMES = {"credit": "Credit Agent", "recon": "Recon Agent", "warehouse": "Warehouse Agent"}
_CHAT_NAMES = {"general": "AI Assistant — General chat", "sap": "AI Assistant — SAP data chat",
               "summarize": "AI Assistant — Write", "myfiles": "My Files — chat with files",
               "document": "My Files — chat with files"}
# Sales Intelligence loads its data with a GET on every page open: one visit per 15 minutes counts once
_VISIT_SECTIONS = {"Sales Intelligence": 15 * 60}


def _conn():
    global _ready
    con = sqlite3.connect(_DB_PATH, timeout=10)
    if not _ready:
        with _lock:
            con.execute("PRAGMA journal_mode=WAL")
            con.execute("""CREATE TABLE IF NOT EXISTS usage (
                id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL, day TEXT NOT NULL,
                email TEXT NOT NULL, section TEXT NOT NULL, path TEXT)""")
            con.execute("CREATE INDEX IF NOT EXISTS ix_usage_day ON usage(day)")
            con.execute("""CREATE TABLE IF NOT EXISTS sent (
                day TEXT PRIMARY KEY, claimed_at REAL, status TEXT, attempts INTEGER DEFAULT 0)""")
            con.commit()
            _ready = True
    return con


def section_of(method: str, path: str, use_case: str = "") -> str | None:
    """The Apex section a request belongs to, or None when it is not a user action."""
    use_case = (use_case or "").strip()
    if path.startswith("/assistant/"):
        if path == "/assistant/transcribe":
            return "Voice input"
        if path == "/assistant/models" or method != "POST":
            return None
        if use_case.startswith("agent:"):
            aid = use_case.split(":", 1)[1].lower()
            return _AGENT_NAMES.get(aid, f"{aid.title()} Agent")
        return _CHAT_NAMES.get(use_case or "general", "AI Assistant — General chat")
    if path == "/sales/cells" and method == "GET":
        return "Sales Intelligence"
    if path == "/sales/chat" and method == "POST":
        return "AI Assistant — SAP data chat"
    if method != "POST":
        return None
    if path in ("/pdf-extractor/extract", "/pdf-extractor/extract-custom"):
        return "PDF Extractor"
    if path.startswith("/po-tracker/") and path != "/po-tracker/detect-columns":
        return "Inventory Hub"
    if path in ("/filehub/upload", "/filehub/query", "/filehub/query-stream"):
        return "My Files"
    if path.startswith("/projects"):
        return "Projects"
    if path.startswith("/parquet/convert"):
        return "Parquet Converter"
    if path == "/ocr/extract":
        return "OCR"
    if path.startswith("/agents/") and path.endswith("/run"):
        aid = path.split("/")[2].lower()
        return _AGENT_NAMES.get(aid, f"{aid.title()} Agent")
    return None


def record(email: str, method: str, path: str, use_case: str = "") -> None:
    """Never raises: usage tracking must not break a request."""
    try:
        if not email or "@" not in email:
            return
        section = section_of(method, path, use_case)
        if not section:
            return
        now = time.time()
        day = datetime.fromtimestamp(now, _IST).date().isoformat()
        with _conn() as con:
            gap = _VISIT_SECTIONS.get(section)
            if gap and con.execute("SELECT 1 FROM usage WHERE email=? AND section=? AND ts>?",
                                   (email.lower(), section, now - gap)).fetchone():
                return
            con.execute("INSERT INTO usage (ts, day, email, section, path) VALUES (?,?,?,?,?)",
                        (now, day, email.lower(), section, path))
    except Exception as e:     # pragma: no cover
        logger.warning("[Usage] record failed: %s", e)


def _is_test(email: str) -> bool:
    e = email.lower()
    return e.startswith(("apex-test", "claude-", "test")) or "@" not in e


def _names() -> dict:
    try:
        import services.rbac_service as rbac
        return {u.email.lower(): u for u in rbac.get_all_users()}
    except Exception:
        pass
    try:     # outside the app (CLI): read rbac.db directly
        from types import SimpleNamespace
        from services.usage_history import _users
        return {e: SimpleNamespace(**u) for e, u in _users().items()}
    except Exception:
        return {}


def report(day: str) -> dict:
    """Usage for one IST day: users, per-section and per-user counts, and the 7 days before it."""
    with _conn() as con:
        rows = [r for r in con.execute("SELECT email, section, ts FROM usage WHERE day=? ORDER BY ts", (day,)) if not _is_test(r[0])]
        d = date.fromisoformat(day)
        week = []
        for i in range(6, -1, -1):
            dd = (d - timedelta(days=i)).isoformat()
            us = {r[0] for r in con.execute("SELECT DISTINCT email FROM usage WHERE day=?", (dd,)) if not _is_test(r[0])}
            week.append((dd, len(us)))
    by_section, by_user = defaultdict(lambda: [set(), 0]), defaultdict(lambda: defaultdict(int))
    first_last = {}
    for email, section, ts in rows:
        by_section[section][0].add(email)
        by_section[section][1] += 1
        by_user[email][section] += 1
        first_last[email] = (first_last.get(email, (ts,))[0], ts)
    try:
        from services.usage_history import day_timeline
        timeline = day_timeline(day)
    except Exception as ex:     # the timeline is extra detail — never block the mail
        logger.warning("[Usage] timeline for %s failed: %s", day, ex)
        timeline = []
    users = _names()
    active_registered = sum(1 for u in users.values() if u.status == "active" and not _is_test(u.email))
    return {
        "day": day, "users": len(by_user), "actions": len(rows), "registered": active_registered,
        "sections": sorted(((s, len(v[0]), v[1]) for s, v in by_section.items()), key=lambda x: (-x[1], -x[2], x[0])),
        "people": sorted(((e, getattr(users.get(e), "name", "") or e.split("@")[0],
                           getattr(users.get(e), "team", "") or getattr(users.get(e), "department", "") or "",
                           sorted(s.items(), key=lambda x: -x[1]), first_last[e]) for e, s in by_user.items()),
                         key=lambda x: -sum(c for _, c in x[3])),
        "week": week, "timeline": timeline,
    }


_TIMELINE_MAX = 400


def _hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, _IST).strftime("%I:%M %p").lstrip("0")


def _nice_day(day: str) -> str:
    return date.fromisoformat(day).strftime("%A, %d %b %Y")


def text_report(r: dict) -> str:
    out = [f"Apex usage — {_nice_day(r['day'])}", "",
           f"Users who used Apex: {r['users']}" + (f" (of {r['registered']} active accounts)" if r["registered"] else ""),
           f"Total actions: {r['actions']}", ""]
    if r["sections"]:
        out.append("Sections used:")
        out += [f"  - {s}: {u} user{'s' if u != 1 else ''}, used {n} time{'s' if n != 1 else ''}" for s, u, n in r["sections"]]
        out += ["", "Who used what:"]
        for email, name, team, secs, (t0, t1) in r["people"]:
            out.append(f"  - {name}{f' ({team})' if team else ''} [{_hm(t0)}–{_hm(t1)}]: " + ", ".join(f"{s} ×{n}" for s, n in secs))
    if r.get("timeline"):
        out += ["", "Timeline (IST):"]
        out += [f"  {_hm(e['ts'])}  {e['name']} — {e['section']}: {e['action']}" for e in r["timeline"][:_TIMELINE_MAX]]
    else:
        out.append("Nobody used Apex on this day.")
    out += ["", "Users per day (last 7 days): " + ", ".join(f"{date.fromisoformat(d).strftime('%d %b')}: {n}" for d, n in r["week"])]
    return "\n".join(out)


def html_report(r: dict) -> str:
    e = html.escape
    th = 'style="text-align:left;padding:8px 10px;background:#f3eefa;color:#3b0a66;font-size:13px;border-bottom:1px solid #e2d8f0"'
    td = 'style="padding:8px 10px;border-bottom:1px solid #eee;font-size:13px;vertical-align:top"'
    tdn = 'style="padding:8px 10px;border-bottom:1px solid #eee;font-size:13px;text-align:right"'
    top = r["sections"][0][0] if r["sections"] else "—"
    kpi = lambda label, value: (f'<td style="padding:12px 16px;background:#faf7fd;border:1px solid #ece4f6;border-radius:8px">'
                                f'<div style="font-size:12px;color:#6b5b7b">{e(label)}</div>'
                                f'<div style="font-size:22px;font-weight:700;color:#3b0a66;margin-top:2px">{e(str(value))}</div></td>')
    parts = [f'<div style="font-family:Segoe UI,Arial,sans-serif;max-width:720px;margin:auto;color:#222">',
             f'<h2 style="color:#590f96;margin:0 0 4px">Apex usage report</h2>',
             f'<div style="color:#666;margin-bottom:16px">{e(_nice_day(r["day"]))}</div>',
             '<table cellspacing="8" style="margin:0 -8px 12px"><tr>',
             kpi("Users who used Apex", f"{r['users']} of {r['registered']}" if r["registered"] else r["users"]), kpi("Total actions", r["actions"]),
             kpi("Most used section", top), "</tr></table>"]
    if r["sections"]:
        parts += ['<h3 style="color:#3b0a66;font-size:15px;margin:18px 0 6px">Sections used</h3>',
                  f'<table cellspacing="0" style="border-collapse:collapse;width:100%"><tr><th {th}>Section</th>'
                  f'<th {th} align="right">Users</th><th {th} align="right">Times used</th></tr>']
        parts += [f"<tr><td {td}>{e(s)}</td><td {tdn}>{u}</td><td {tdn}>{n}</td></tr>" for s, u, n in r["sections"]]
        parts += ["</table>", '<h3 style="color:#3b0a66;font-size:15px;margin:18px 0 6px">Who used what</h3>',
                  f'<table cellspacing="0" style="border-collapse:collapse;width:100%"><tr><th {th}>User</th>'
                  f'<th {th}>Sections used</th><th {th}>First use</th><th {th}>Last use</th><th {th} align="right">Actions</th></tr>']
        for email, name, team, secs, (t0, t1) in r["people"]:
            who = f"<b>{e(name)}</b>" + (f'<br><span style="color:#888;font-size:12px">{e(team)}</span>' if team else "")
            parts.append(f"<tr><td {td}>{who}</td><td {td}>" + "<br>".join(f"{e(s)} ×{n}" for s, n in secs) +
                         f"</td><td {td}>{_hm(t0)}</td><td {td}>{_hm(t1)}</td><td {tdn}>{sum(n for _, n in secs)}</td></tr>")
        parts.append("</table>")
    if r.get("timeline"):
        tl = r["timeline"]
        parts += ['<h3 style="color:#3b0a66;font-size:15px;margin:18px 0 6px">Timeline — who used what, when</h3>',
                  f'<table cellspacing="0" style="border-collapse:collapse;width:100%"><tr><th {th}>Time (IST)</th>'
                  f'<th {th}>User</th><th {th}>Section</th><th {th}>What they did</th></tr>']
        for ev in tl[:_TIMELINE_MAX]:
            muted = ev["section"] in ("Account", "Login")
            st = ' style="color:#888"' if muted else ""
            parts.append(f'<tr{st}><td {td} nowrap>{_hm(ev["ts"])}</td><td {td}>{e(ev["name"])}</td>'
                         f'<td {td}>{e(ev["section"])}</td><td {td}>{e(ev["action"])}</td></tr>')
        parts.append("</table>")
        if len(tl) > _TIMELINE_MAX:
            parts.append(f'<p style="font-size:12px;color:#666">+{len(tl) - _TIMELINE_MAX} more rows in the attached Excel.</p>')
    else:
        parts.append('<p style="color:#666">Nobody used Apex on this day.</p>')
    peak = max([n for _, n in r["week"]] + [1])
    bars = "".join(f'<td style="vertical-align:bottom;text-align:center;padding:0 6px;font-size:11px;color:#666">'
                   f'<div style="font-weight:600;color:#3b0a66">{n}</div>'
                   f'<div style="background:#8b5cf6;width:28px;height:{max(2, int(60 * n / peak))}px;margin:2px auto;border-radius:3px"></div>'
                   f'{date.fromisoformat(d).strftime("%d %b")}</td>' for d, n in r["week"])
    parts += ['<h3 style="color:#3b0a66;font-size:15px;margin:18px 0 6px">Users per day — last 7 days</h3>',
              f'<table cellspacing="0"><tr>{bars}</tr></table>',
              '<p style="font-size:11px;color:#999;margin-top:24px">Sent automatically by Apex every morning. '
              'An action is one chat message, PDF extraction, agent run, report or upload; '
              'a Sales Intelligence visit counts once per 15 minutes. Test accounts are not counted. '
              'The attached Excel (Apex_Usage_Log.xlsx) has every entry since the first account, with charts on a separate sheet.</p></div>']
    return "".join(parts)


def send(day: str, to: list[str]) -> str:
    host = os.getenv("SMTP_HOST", "")
    if not host:
        raise RuntimeError("SMTP is not configured on this server")
    user, password = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASS", "")
    sender = os.getenv("SMTP_FROM", "admin@rptechindia.com")
    r = report(day)
    msg = MIMEMultipart("mixed")
    body = MIMEMultipart("alternative")
    msg["Subject"] = f"Apex usage — {date.fromisoformat(day).strftime('%d %b %Y')}: {r['users']} users, {r['actions']} actions"
    msg["From"] = user or sender
    msg["To"] = ", ".join(to)
    body.attach(MIMEText(text_report(r), "plain", "utf-8"))
    body.attach(MIMEText(html_report(r), "html", "utf-8"))
    msg.attach(body)
    try:     # the full log as Excel — the mail still goes out if building it fails
        from email.mime.application import MIMEApplication
        from services.usage_history import build_excel
        with open(build_excel(), "rb") as f:
            part = MIMEApplication(f.read(), _subtype="vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        part.add_header("Content-Disposition", "attachment", filename="Apex_Usage_Log.xlsx")
        msg.attach(part)
    except Exception as ex:
        logger.warning("[Usage] Excel attachment failed: %s", ex)
    with smtplib.SMTP(host, int(os.getenv("SMTP_PORT", "25")), timeout=30) as s:
        if user and password:
            s.login(user, password)
        refused = s.sendmail(sender, to, msg.as_string())
    return f"sent to {', '.join(t for t in to if t not in refused)}" + (f"; refused: {', '.join(refused)}" if refused else "")


def _recipients() -> list[str]:
    return [t.strip() for t in os.getenv("USAGE_REPORT_TO", "").split(",") if t.strip()]


def _tick() -> None:
    to = _recipients()
    if not to:
        return
    now = datetime.now(_IST)
    if now.hour < int(os.getenv("USAGE_REPORT_HOUR", "9")):
        return
    day = (now.date() - timedelta(days=1)).isoformat()
    with _conn() as con:
        row = con.execute("SELECT status, attempts, claimed_at FROM sent WHERE day=?", (day,)).fetchone()
        if row is None:
            attempts = 1
            cur = con.execute("INSERT OR IGNORE INTO sent (day, claimed_at, status, attempts) VALUES (?,?,'sending',1)",
                              (day, time.time()))
        else:
            status, attempts, claimed = row
            age = time.time() - (claimed or 0)
            # retry a failed send after 10 minutes (3 tries); take over a send whose worker died (30 minutes)
            if not ((status == "failed" and attempts < 3 and age > 600) or (status == "sending" and age > 1800)):
                return
            attempts += 1
            cur = con.execute("UPDATE sent SET claimed_at=?, status='sending', attempts=? WHERE day=? AND claimed_at=?",
                              (time.time(), attempts, day, claimed))
        if cur.rowcount != 1:
            return      # another worker claimed it
    try:
        result = send(day, to)
        status = "sent"
        logger.info("[Usage] daily report for %s %s", day, result)
    except Exception as e:
        status = "failed" if attempts < 3 else "gave up"
        logger.error("[Usage] daily report for %s failed (attempt %d): %s", day, attempts, e)
    with _conn() as con:
        con.execute("UPDATE sent SET status=? WHERE day=?", (status, day))
        con.execute("DELETE FROM usage WHERE ts < ?", (time.time() - _KEEP_DAYS * 86400,))


_started = False


def start_scheduler() -> None:
    global _started
    if _started:
        return
    _started = True

    def loop():
        while True:
            try:
                _tick()
            except Exception as e:     # pragma: no cover
                logger.error("[Usage] scheduler: %s", e)
            time.sleep(60)
    threading.Thread(target=loop, name="usage-report", daemon=True).start()
    logger.info("[Usage] daily report scheduler started (to=%s, hour=%s)", _recipients() or "nobody",
                os.getenv("USAGE_REPORT_HOUR", "9"))


if __name__ == "__main__":     # pragma: no cover
    import sys
    cmd, day = sys.argv[1], sys.argv[2]
    if cmd == "preview":
        print(text_report(report(day)))
    elif cmd == "html":
        print(html_report(report(day)))
    elif cmd == "send":
        print(send(day, sys.argv[3].split(",")))
