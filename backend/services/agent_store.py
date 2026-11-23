"""Storage for the agent engine: runs, every tool call, approvals, agent reports.

SQLite file in backend/data (APEX_AGENT_DB), plain SQL only (TEXT/INTEGER, no
SQLite-only features beyond AUTOINCREMENT) so it can move to Postgres later.
Each environment has its own file — staging and production never share it.
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid

DB_PATH = os.getenv(
    "APEX_AGENT_DB",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "agent_engine.db"),
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id            TEXT PRIMARY KEY,
    agent_id      TEXT NOT NULL,
    user_email    TEXT NOT NULL,
    trigger       TEXT NOT NULL,          -- chat | schedule | event | manual
    prompt        TEXT NOT NULL,
    status        TEXT NOT NULL,          -- running | done | error | step_limit
    steps         INTEGER NOT NULL DEFAULT 0,
    answer        TEXT,
    error         TEXT,
    started_at    REAL NOT NULL,
    finished_at   REAL
);
CREATE TABLE IF NOT EXISTS agent_tool_calls (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id        TEXT NOT NULL,
    step          INTEGER NOT NULL,
    agent_id      TEXT NOT NULL,
    user_email    TEXT NOT NULL,
    tool          TEXT NOT NULL,
    arguments     TEXT NOT NULL,          -- JSON as the model sent it
    ok            INTEGER NOT NULL,       -- 1 ran fine, 0 refused / failed
    result        TEXT,                   -- first 4000 chars of what the model was shown
    result_chars  INTEGER,
    error         TEXT,
    ms            INTEGER,
    created_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tool_calls_run ON agent_tool_calls(run_id);
CREATE TABLE IF NOT EXISTS agent_approvals (
    id            TEXT PRIMARY KEY,
    agent_id      TEXT NOT NULL,
    run_id        TEXT,
    requested_by  TEXT NOT NULL,          -- the user whose chat / schedule proposed it
    kind          TEXT NOT NULL,          -- email | ticket
    title         TEXT NOT NULL,
    payload       TEXT NOT NULL,          -- JSON: what would be sent
    status        TEXT NOT NULL,          -- pending | approved | rejected | sent | failed
    decided_by    TEXT,
    decided_at    REAL,
    result        TEXT,
    created_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_approvals_status ON agent_approvals(status);
CREATE TABLE IF NOT EXISTS agent_policy_blocks (     -- hard-rule refusals (services/agent_policy)
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            REAL NOT NULL,
    stage         TEXT NOT NULL,          -- propose_email | add_approval | execute
    agent_id      TEXT,
    requested_by  TEXT,
    run_id        TEXT,
    rule          TEXT NOT NULL,          -- external_recipient
    detail        TEXT NOT NULL           -- JSON list of what was blocked
);
CREATE TABLE IF NOT EXISTS agent_reports (
    id            TEXT PRIMARY KEY,
    agent_id      TEXT NOT NULL,
    run_id        TEXT,
    job           TEXT,                   -- schedule / event name that produced it
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,          -- markdown
    created_at    REAL NOT NULL
);
"""

_lock = threading.Lock()
_ready = set()


def _conn():
    conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    if DB_PATH not in _ready:
        with _lock:
            if DB_PATH not in _ready:
                os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
                conn.executescript(_SCHEMA)
                conn.execute("PRAGMA journal_mode=WAL")
                _ready.add(DB_PATH)
    return conn


def _rows(cur):
    return [dict(r) for r in cur.fetchall()]


# ── Runs + tool calls ────────────────────────────────────────────────────────
def start_run(agent_id, user_email, trigger, prompt) -> str:
    run_id = uuid.uuid4().hex
    with _conn() as c:
        c.execute("INSERT INTO agent_runs (id, agent_id, user_email, trigger, prompt, status, started_at)"
                  " VALUES (?, ?, ?, ?, ?, 'running', ?)", (run_id, agent_id, user_email, trigger, prompt, time.time()))
    return run_id


def finish_run(run_id, status, steps, answer=None, error=None):
    with _conn() as c:
        c.execute("UPDATE agent_runs SET status=?, steps=?, answer=?, error=?, finished_at=? WHERE id=?",
                  (status, steps, answer, error, time.time(), run_id))


def log_tool_call(run_id, step, agent_id, user_email, tool, arguments, ok, result=None, error=None, ms=None):
    with _conn() as c:
        c.execute("INSERT INTO agent_tool_calls (run_id, step, agent_id, user_email, tool, arguments, ok, result,"
                  " result_chars, error, ms, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                  (run_id, step, agent_id, user_email, tool, arguments, 1 if ok else 0,
                   (result or "")[:4000], len(result or ""), error, ms, time.time()))


def recent_runs(limit=50, agent_id=None):
    sql, args = "SELECT * FROM agent_runs", []
    if agent_id:
        sql, args = sql + " WHERE agent_id=?", [agent_id]
    with _conn() as c:
        return _rows(c.execute(sql + " ORDER BY started_at DESC LIMIT ?", args + [limit]))


def tool_calls_for(run_id):
    with _conn() as c:
        return _rows(c.execute("SELECT * FROM agent_tool_calls WHERE run_id=? ORDER BY id", (run_id,)))


# ── Approvals ────────────────────────────────────────────────────────────────
def add_approval(agent_id, run_id, requested_by, kind, title, payload: dict) -> str:
    """Raises agent_policy.PolicyError for an outside recipient — such items never enter Approvals."""
    from services import agent_policy
    if kind in agent_policy.SEND_KINDS:
        agent_policy.check_recipients(payload.get("to") or [], where="add_approval", agent_id=agent_id,
                                      requested_by=requested_by, run_id=run_id or "")
    aid = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute("INSERT INTO agent_approvals (id, agent_id, run_id, requested_by, kind, title, payload, status,"
                  " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)",
                  (aid, agent_id, run_id, requested_by, kind, title, json.dumps(payload), time.time()))
    return aid


def _approval(row):
    if row is None:
        return None
    d = dict(row)
    d["payload"] = json.loads(d["payload"])
    return d


def get_approval(aid):
    with _conn() as c:
        return _approval(c.execute("SELECT * FROM agent_approvals WHERE id=?", (aid,)).fetchone())


def list_approvals(status=None, requested_by=None, limit=100, agent_id=None):
    sql, where, args = "SELECT * FROM agent_approvals", [], []
    if agent_id:
        where.append("agent_id=?"); args.append(agent_id)
    if status:
        where.append("status=?"); args.append(status)
    if requested_by:
        where.append("requested_by=?"); args.append(requested_by)
    if where:
        sql += " WHERE " + " AND ".join(where)
    with _conn() as c:
        return [_approval(r) for r in c.execute(sql + " ORDER BY created_at DESC LIMIT ?", args + [limit]).fetchall()]


def claim_approval(aid, new_status, decided_by) -> bool:
    """pending -> approved/rejected, atomically: two people clicking at once can't both win."""
    with _conn() as c:
        cur = c.execute("UPDATE agent_approvals SET status=?, decided_by=?, decided_at=? WHERE id=? AND status='pending'",
                        (new_status, decided_by, time.time(), aid))
        return cur.rowcount == 1


def set_approval_result(aid, status, result):
    with _conn() as c:
        c.execute("UPDATE agent_approvals SET status=?, result=? WHERE id=?", (status, result, aid))


def log_policy_block(stage, agent_id, requested_by, run_id, rule, detail):
    with _conn() as c:
        c.execute("INSERT INTO agent_policy_blocks (at, stage, agent_id, requested_by, run_id, rule, detail)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?)",
                  (time.time(), stage, agent_id or "", requested_by or "", run_id or "", rule, json.dumps(detail)))


def list_policy_blocks(limit=100):
    with _conn() as c:
        return _rows(c.execute("SELECT * FROM agent_policy_blocks ORDER BY id DESC LIMIT ?", (limit,)))


# ── Reports (background job results shown in Apex) ───────────────────────────
def add_report(agent_id, run_id, job, title, body) -> str:
    rid = uuid.uuid4().hex[:12]
    with _conn() as c:
        c.execute("INSERT INTO agent_reports (id, agent_id, run_id, job, title, body, created_at)"
                  " VALUES (?, ?, ?, ?, ?, ?, ?)", (rid, agent_id, run_id, job, title, body, time.time()))
    return rid


def list_reports(agent_ids, limit=50):
    if not agent_ids:
        return []
    marks = ",".join("?" * len(agent_ids))
    with _conn() as c:
        return _rows(c.execute(f"SELECT * FROM agent_reports WHERE agent_id IN ({marks})"
                               " ORDER BY created_at DESC LIMIT ?", list(agent_ids) + [limit]))
