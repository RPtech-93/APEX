"""Full Apex activity history (since the first account) + the maintained Excel log.

usage.db (services/usage_log) only exists since 2026-11-16. Everything before that is rebuilt
from what the server already kept, and every row says where it came from (Source column):

  Account        rbac.db audit_log: signed up, created by admin, approved, password set
  Usage tracker  usage.db: every user action from the moment it was switched on (exact)
  Agent run      agent_engine.db agent_runs: the question asked to an agent
  Project        user_files/*/projects: project created, file added, question asked
  My Files       user_files/*/manifest.json: file uploaded / AI saved an Excel for the user
  LLM log        llm_requests.db (from 29 Oct): chat / PDF extraction by a known user
  Server log     ~/.pm2/logs/apex-backend-error.log: logins (only the ones the server logged)

From the usage tracker's start onward only the tracker (plus account events and logins) is used,
so nothing is counted twice. Test accounts and accounts that no longer exist are left out.
Chat history before 16 Nov lived only in the users' browsers and cannot be recovered; PDF
Extractor runs before 13 Nov were not linked to a user.

build_excel(path) writes the whole log; usage_log.send() attaches it to the daily email.
"""
from __future__ import annotations

import glob
import json
import os
import re
import sqlite3
from collections import defaultdict
from datetime import datetime
from zoneinfo import ZoneInfo

_IST = ZoneInfo("Asia/Kolkata")
_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_DATA = os.path.join(_BACKEND, "data")
_USER_FILES = os.path.join(os.path.dirname(_BACKEND), "user_files")
_PM2_LOG = os.path.expanduser("~/.pm2/logs/apex-backend-error.log")
EXCEL_PATH = os.path.join(_DATA, "usage_reports", "Apex_Usage_Log.xlsx")

# sections that are not "using Apex" — shown in the log, not counted as actions
NON_ACTION = {"Account", "Login"}

_PATH_ACTION = {
    "/assistant/stream": "Sent a chat message",
    "/assistant/stream-file": "Sent a chat message with a file",
    "/assistant/transcribe": "Used voice input",
    "/sales/cells": "Opened Sales Intelligence dashboard",
    "/sales/chat": "Asked a SAP data question",
    "/pdf-extractor/extract": "Extracted data from a PDF",
    "/pdf-extractor/extract-custom": "Extracted chosen fields from a PDF",
    "/filehub/upload": "Uploaded a file",
    "/filehub/query": "Asked a question about a file",
    "/filehub/query-stream": "Asked a question about a file",
    "/ocr/extract": "Ran OCR on a document",
}


def action_of(section: str, path: str) -> str:
    path = path or ""
    if path in _PATH_ACTION:
        return _PATH_ACTION[path]
    if path.startswith("/po-tracker/"):
        return "Inventory Hub: " + path.split("/", 2)[2].replace("-", " ").replace("/", " ")
    if path.startswith("/projects"):
        return "Worked in Projects"
    if path.startswith("/parquet/convert"):
        return "Converted a file to Parquet"
    if path.startswith("/agents/"):
        return "Ran an agent"
    return f"Used {section}"


def _ist(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, _IST)


def _iso_ts(s: str) -> float | None:
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except Exception:
        return None


def _short(text: str, n: int = 160) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    return text if len(text) <= n else text[: n - 1] + "…"


def _users() -> dict:
    con = sqlite3.connect(os.path.join(_DATA, "rbac.db"))
    con.row_factory = sqlite3.Row
    out = {}
    for r in con.execute("SELECT * FROM users"):
        out[r["email"].lower()] = dict(r)
    return out


def _is_test(email: str) -> bool:
    e = email.lower()
    return e.startswith(("apex-test", "claude-", "zz-claude", "test", "itintern", "it_intern", "apex_selftest",
                         "selftest", "x@")) or "@" not in e


def _tracker_start() -> float | None:
    try:
        con = sqlite3.connect(os.path.join(_DATA, "usage.db"))
        return con.execute("SELECT MIN(ts) FROM usage").fetchone()[0]
    except Exception:
        return None


def _ev(ts, email, section, action, source):
    return {"ts": ts, "email": (email or "").lower(), "section": section, "action": action, "source": source}


def _account_events():
    con = sqlite3.connect(os.path.join(_DATA, "rbac.db"))
    label = {"user.signup": "Signed up", "user.create": "Account created by admin",
             "user.approved": "Account approved", "user.set_password": "Set password (first login ready)"}
    for action, actor, target, ts in con.execute(
            "SELECT action, actor_email, target_email, created_at FROM audit_log WHERE action IN (%s)"
            % ",".join("?" * len(label)), tuple(label)):
        who = target if target and "@" in target else actor
        extra = f" (by {actor})" if action in ("user.create", "user.approved") and actor else ""
        yield _ev(ts, who, "Account", label[action] + extra, "Account")


def _tracker_events():
    con = sqlite3.connect(os.path.join(_DATA, "usage.db"))
    for ts, email, section, path in con.execute("SELECT ts, email, section, path FROM usage"):
        yield _ev(ts, email, section, action_of(section, path), "Usage tracker")


def _agent_events():
    try:
        con = sqlite3.connect(os.path.join(_DATA, "agent_engine.db"))
        rows = con.execute("SELECT agent_id, user_email, trigger, prompt, started_at FROM agent_runs").fetchall()
    except Exception:
        return
    for aid, email, trigger, prompt, ts in rows:
        if trigger != "chat":
            continue
        yield _ev(ts, email, f"{aid.title()} Agent", f'Asked: "{_short(prompt)}"', "Agent run")


def _email_of_dir(d: str) -> str:
    name = os.path.basename(d)
    if not name.endswith("_rptechindia_com"):
        return ""
    return name[: -len("_rptechindia_com")] + "@rptechindia.com"


def _file_events(known: set):
    by_key = {}
    for e in known:     # folder names replace "." with "_" — map them back to the real email
        by_key[e.split("@")[0].replace(".", "_") + "@rptechindia.com"] = e
    for d in glob.glob(os.path.join(_USER_FILES, "*")):
        email = by_key.get(_email_of_dir(d))
        if not email:
            continue
        try:
            for f in json.load(open(os.path.join(d, "manifest.json"))):
                ts = _iso_ts(f.get("created", ""))
                if ts is None:
                    continue
                name = f.get("original_name", "")
                if name.startswith("Financial_template_"):
                    yield _ev(ts, email, "Credit Agent", f"Credit Agent made Excel: {name}", "My Files")
                else:
                    yield _ev(ts, email, "My Files", f"Uploaded file: {name}", "My Files")
        except Exception:
            pass
        projects = {}
        try:
            for p in json.load(open(os.path.join(d, "projects_manifest.json"))):
                projects[p["id"]] = p.get("name", "")
                ts = _iso_ts(p.get("created", ""))
                if ts:
                    yield _ev(ts, email, "Projects", f'Created project "{p.get("name", "")}"', "Project")
        except Exception:
            pass
        for pd in glob.glob(os.path.join(d, "projects", "*")):
            pname = projects.get(os.path.basename(pd), os.path.basename(pd))
            try:
                for f in json.load(open(os.path.join(pd, "files.json"))):
                    ts = _iso_ts(f.get("created", ""))
                    if ts:
                        yield _ev(ts, email, "Projects", f'Added file to "{pname}": {f.get("original_name", "")}', "Project")
            except Exception:
                pass
            try:
                for m in json.load(open(os.path.join(pd, "history.json"))):
                    ts = _iso_ts(m.get("time", ""))
                    if ts and m.get("role") == "user":
                        yield _ev(ts, email, "Projects", f'Asked in "{pname}": "{_short(m.get("text", ""))}"', "Project")
            except Exception:
                pass


def _llm_events():
    try:
        con = sqlite3.connect(os.path.join(_DATA, "llm_requests.db"))
        rows = con.execute("SELECT ts, email, path FROM llm_requests WHERE email LIKE '%@%' ORDER BY ts").fetchall()
    except Exception:
        return
    last = {}
    for ts, email, path in rows:
        if path in ("/assistant/stream", "/assistant/stream-file"):
            section, action = "AI Assistant", _PATH_ACTION[path]
        elif path in ("/pdf-extractor/extract", "/pdf-extractor/extract-custom"):
            section, action = "PDF Extractor", _PATH_ACTION[path]
        else:
            continue
        key = (email, section)
        if ts - last.get(key, 0) < 60:     # one user action makes several model calls
            continue
        last[key] = ts
        yield _ev(ts, email, section, action, "LLM log")


_LOGIN_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}),\d+ \S+ apex: \[employee-profile\] ([\w.+-]+@rptechindia\.com):")


def _login_events():
    try:
        lines = open(_PM2_LOG, errors="ignore")
    except Exception:
        return
    last = {}
    for line in lines:
        m = _LOGIN_RE.match(line)
        if not m:
            continue
        ts = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=_IST).timestamp()
        email = m.group(2).lower()
        if ts - last.get(email, 0) < 300:
            continue
        last[email] = ts
        yield _ev(ts, email, "Login", "Logged in", "Server log")


def all_events() -> tuple[list[dict], dict]:
    """Every known activity row, oldest first, enriched with name/team; plus the users table."""
    users = _users()
    known = {e for e in users if not _is_test(e)}
    start = _tracker_start() or float("inf")
    events = list(_account_events()) + list(_tracker_events()) + list(_login_events())
    for ev in list(_agent_events()) + list(_file_events(known)) + list(_llm_events()):
        if ev["ts"] < start:      # from the tracker's start the tracker is the record
            events.append(ev)
    out, seen = [], set()
    for ev in sorted(events, key=lambda e: e["ts"]):
        if ev["email"] not in known:
            continue
        if ev["source"] != "Usage tracker":     # tracker rows are exact (a batch of PDFs = many rows)
            k = (round(ev["ts"]), ev["email"], ev["action"])
            if k in seen:
                continue
            seen.add(k)
        u = users[ev["email"]]
        ev["name"] = u.get("name") or ev["email"].split("@")[0]
        ev["team"] = u.get("team") or u.get("department") or ""
        out.append(ev)
    return out, {e: users[e] for e in known}


def day_timeline(day: str) -> list[dict]:
    """The rows of one IST day (all sources), oldest first — for the daily email."""
    events, _ = all_events()
    return [e for e in events if _ist(e["ts"]).date().isoformat() == day]


def build_excel(path: str = EXCEL_PATH) -> str:
    from openpyxl import Workbook
    from openpyxl.chart import BarChart, Reference
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    events, users = all_events()
    wb = Workbook()
    head_font, head_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="590F96")

    def sheet(ws, header, rows, widths):
        ws.append(header)
        for c in ws[1]:
            c.font, c.fill = head_font, head_fill
            c.alignment = Alignment(vertical="center")
        for r in rows:
            ws.append(r)
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"
        if rows:
            ws.auto_filter.ref = ws.dimensions

    # 1. every entry
    ws = wb.active
    ws.title = "All Activity"
    rows = []
    for e in reversed(events):    # newest first
        t = _ist(e["ts"])
        rows.append([t.date(), t.strftime("%H:%M:%S"), t.strftime("%A"), e["name"], e["email"], e["team"],
                     e["section"], e["action"], "No" if e["section"] in NON_ACTION else "Yes", e["source"]])
    sheet(ws, ["Date", "Time (IST)", "Day", "User", "Email", "Team", "Section", "What they did",
               "Counted as action", "Source"], rows, [12, 11, 11, 20, 34, 16, 28, 80, 10, 14])
    for r in ws.iter_rows(min_row=2, max_col=1):
        r[0].number_format = "DD-MMM-YYYY"

    acts = [e for e in events if e["section"] not in NON_ACTION]

    # 2. per day
    per_day = defaultdict(lambda: [set(), 0, defaultdict(int)])
    for e in acts:
        d = per_day[_ist(e["ts"]).date()]
        d[0].add(e["name"])
        d[1] += 1
        d[2][e["section"]] += 1
    ws = wb.create_sheet("Daily Summary")
    sheet(ws, ["Date", "Users", "Actions", "Who", "Sections used"],
          [[d, len(v[0]), v[1], ", ".join(sorted(v[0])),
            ", ".join(f"{s} ×{n}" for s, n in sorted(v[2].items(), key=lambda x: -x[1]))]
           for d, v in sorted(per_day.items(), reverse=True)], [12, 8, 9, 50, 90])
    for r in ws.iter_rows(min_row=2, max_col=1):
        r[0].number_format = "DD-MMM-YYYY"

    # 3. per user
    per_user = defaultdict(lambda: [None, None, 0, set(), defaultdict(int)])
    for e in acts:
        u = per_user[e["email"]]
        u[0] = u[0] or e["ts"]
        u[1] = e["ts"]
        u[2] += 1
        u[3].add(_ist(e["ts"]).date())
        u[4][e["section"]] += 1
    ws = wb.create_sheet("User Summary")
    urows = []
    for email, u in sorted(users.items(), key=lambda x: -per_user[x[0]][2] if x[0] in per_user else 0):
        p = per_user.get(email)
        urows.append([u.get("name") or email, email, u.get("team") or u.get("department") or "", u.get("role", ""),
                      u.get("status", ""), _ist(u["created_at"]).strftime("%d-%b-%Y %H:%M") if u.get("created_at") else "",
                      _ist(p[0]).strftime("%d-%b-%Y %H:%M") if p else "", _ist(p[1]).strftime("%d-%b-%Y %H:%M") if p else "",
                      len(p[3]) if p else 0, p[2] if p else 0,
                      ", ".join(f"{s} ×{n}" for s, n in sorted(p[4].items(), key=lambda x: -x[1])) if p else "Not used yet"])
    sheet(ws, ["User", "Email", "Team", "Role", "Status", "Account created", "First used", "Last used",
               "Days active", "Total actions", "Sections used"], urows, [20, 34, 16, 10, 9, 17, 17, 17, 11, 12, 90])

    # 4. per section
    per_sec = defaultdict(lambda: [set(), 0, None])
    for e in acts:
        s = per_sec[e["section"]]
        s[0].add(e["name"])
        s[1] += 1
        s[2] = e["ts"]
    ws = wb.create_sheet("Section Summary")
    srows = sorted(([s, len(v[0]), v[1], _ist(v[2]).strftime("%d-%b-%Y %H:%M"), ", ".join(sorted(v[0]))]
                    for s, v in per_sec.items()), key=lambda r: -r[2])
    sheet(ws, ["Section", "Users", "Times used", "Last used", "Who"], srows, [32, 8, 11, 17, 90])

    # 5. charts on their own sheet, fed from a small data block on the same sheet
    ws = wb.create_sheet("Charts")
    ws["A1"], ws["A1"].font = "Apex usage charts (data below each chart is from the other sheets)", Font(bold=True, size=13)
    days = sorted(per_day.items())
    ws.append([])
    ws.append(["Date", "Users", "Actions"])
    r0 = ws.max_row
    for d, v in days:
        ws.append([d.strftime("%d-%b"), len(v[0]), v[1]])
    r1 = ws.max_row

    def bar(title, ycol, rmin, rmax, anchor, xtitle, color, cats_col=1, horizontal=False):
        ch = BarChart()
        ch.type = "bar" if horizontal else "col"
        ch.title, ch.y_axis.title, ch.x_axis.title = title, None, xtitle
        ch.add_data(Reference(ws, min_col=ycol, min_row=rmin, max_row=rmax), titles_from_data=True)
        ch.set_categories(Reference(ws, min_col=cats_col, min_row=rmin + 1, max_row=rmax))
        ch.legend = None
        ch.series[0].graphicalProperties.solidFill = color
        ch.height, ch.width = 9, 26
        ws.add_chart(ch, anchor)

    if days:
        bar("Users per day", 2, r0, r1, "F3", "Date", "8B5CF6")
        bar("Actions per day", 3, r0, r1, "F22", "Date", "590F96")
    ws.append([])
    ws.append(["Section", "Times used"])
    s0 = ws.max_row
    for r in srows:
        ws.append([r[0], r[2]])
    s1 = ws.max_row
    if srows:
        bar("Times used per section", 2, s0, s1, "F41", None, "A78BFA", horizontal=True)
    ws.append([])
    ws.append(["User", "Actions"])
    u0 = ws.max_row
    for r in urows:
        if r[9]:
            ws.append([r[0], r[9]])
    u1 = ws.max_row
    if u1 > u0:
        bar("Actions per user", 2, u0, u1, "F60", None, "6D28D9", horizontal=True)
    ws.column_dimensions["A"].width = 30

    # 6. how to read it
    ws = wb.create_sheet("About")
    start = _tracker_start()
    notes = [
        ["Apex usage log", ""],
        ["Generated", datetime.now(_IST).strftime("%d-%b-%Y %H:%M IST")],
        ["Rows in All Activity", len(events)],
        ["Exact tracking since", _ist(start).strftime("%d-%b-%Y %H:%M IST") if start else "—"],
        ["", ""],
        ["Source", "What it means"],
        ["Usage tracker", "Exact record of every action (chat message, PDF extraction, agent run, upload ...) since the date above."],
        ["Account", "Signed up / created by admin / approved / password set (from the admin audit log)."],
        ["Agent run", "Question asked to an agent (e.g. Warehouse Agent) — before exact tracking."],
        ["Project", "Project created, file added, or question asked in Projects — before exact tracking."],
        ["My Files", "File uploaded to My Files, or Excel saved there by the Credit Agent — before exact tracking."],
        ["LLM log", "Chat / PDF extraction by a known user, from 29-Oct (when model-call logging started) — before exact tracking."],
        ["Server log", "Login seen in the server log. Only some logins were logged, so this is not a full login list."],
        ["", ""],
        ["Limits", "Chat messages before 16-Nov were kept only in users' browsers, so they cannot be listed. "
                   "PDF Extractor runs before 13-Nov were not linked to a user. Test accounts are left out. "
                   "Login and Account rows are shown but not counted as actions."],
    ]
    for r in notes:
        ws.append(r)
    for c in ("A1", "A6", "B6", "A15"):
        ws[c].font = Font(bold=True)
    ws.column_dimensions["A"].width, ws.column_dimensions["B"].width = 24, 120

    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    wb.save(tmp)
    os.replace(tmp, path)
    return path


if __name__ == "__main__":     # pragma: no cover
    p = build_excel()
    ev, _ = all_events()
    print(p, len(ev), "rows")
