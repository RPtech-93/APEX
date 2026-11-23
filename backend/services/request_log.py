"""Per-request log of every model call: who asked, from which feature, which
DGX Spark served it, how long it took. Shown on the "Request logs" page
(/dashboard/request-logs), which only REQUEST_LOG_VIEWERS can open.

The machine comes from the X-Backend-Used header vllm-lb (~/ollama_lb.py) adds
to every reply; calls that go straight to one Spark (OCR, Credit vision, Ollama)
are named from the URL's host via DGX_HOSTS.

Who/what: app.py's before_request stores the caller per thread (set_caller).
Gunicorn gthread runs a streamed response body on the same thread right after
the view, so streaming chats keep their user. Work started on other threads
(ThreadPoolExecutor, background jobs) has no caller and is logged as "background".

Logging never breaks a model call — every failure here is swallowed.
"""
import logging
import os
import random
import sqlite3
import threading
import time
from urllib.parse import urlparse

logger = logging.getLogger("apex.request_log")

_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "llm_requests.db")
KEEP_DAYS = 30

VIEWERS = {e.strip().lower() for e in os.getenv(
    "REQUEST_LOG_VIEWERS", "jeetendra.dhakane@rptechindia.com,prarthana.bhalerao@rptechindia.com").split(",") if e.strip()}

# Same names vllm-lb puts in X-Backend-Used, so both kinds of call group together.
DGX_HOSTS = {
    "127.0.0.1": "spark-097c (local)",
    "localhost": "spark-097c (local)",
    "192.168.200.11": "spark-60ea (QSFP)",
}

# What the page's status cards ping (GET <url>, 200 = up).
HEALTH_CHECKS = [
    ("spark-097c (local)", "Chat (qwen3-coder)", "http://127.0.0.1:8100/health"),
    ("spark-097c (local)", "Vision (qwen3-vl)", "http://127.0.0.1:8200/health"),
    ("spark-097c (local)", "OCR", "http://127.0.0.1:8000/health"),
    ("spark-60ea (QSFP)", "Chat (qwen3-coder)", "http://192.168.200.11:8100/health"),
    ("spark-60ea (QSFP)", "Vision (qwen3-vl)", "http://192.168.200.11:8200/health"),
    ("spark-60ea (QSFP)", "OCR", "http://192.168.200.11:8000/health"),
]

_local = threading.local()
_init_lock = threading.Lock()
_ready = False


def can_view(email):
    return (email or "").strip().lower() in VIEWERS


def set_caller(email, path):
    """Called once per HTTP request (app.py before_request)."""
    _local.email = email or "anon"
    _local.path = path or ""


def _caller():
    return getattr(_local, "email", None) or "background", getattr(_local, "path", None) or ""


def carry(fn):
    """fn, logging as the current caller when a thread pool runs it on another thread."""
    email, path = _caller()

    def run(*args, **kwargs):
        set_caller(email, path)
        return fn(*args, **kwargs)
    return run


def machine_for(url, response=None):
    if response is not None:
        name = response.headers.get("X-Backend-Used")
        if name:
            return name
    host = urlparse(url or "").hostname or ""
    return DGX_HOSTS.get(host, host or "unknown")


def _connect():
    global _ready
    con = sqlite3.connect(_DB_PATH, timeout=5)
    if not _ready:
        with _init_lock:
            if not _ready:
                con.execute("PRAGMA journal_mode=WAL")
                con.execute("""CREATE TABLE IF NOT EXISTS llm_requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts REAL NOT NULL, email TEXT, path TEXT, kind TEXT, model TEXT,
                    machine TEXT, status TEXT, http_status INTEGER, duration_ms INTEGER,
                    prompt_tokens INTEGER, completion_tokens INTEGER, error TEXT)""")
                con.execute("CREATE INDEX IF NOT EXISTS ix_llm_requests_ts ON llm_requests(ts)")
                con.commit()
                _ready = True
    return con


def record(kind, model, url, started, response=None, status="ok", usage=None, error=None):
    """kind: chat | stream | tools | ocr | vision.  status: ok | error | stopped."""
    try:
        email, path = _caller()
        usage = usage or {}
        http_status = getattr(response, "status_code", None)
        if status == "ok" and http_status is not None and http_status >= 400:
            status = "error"
        con = _connect()
        try:
            con.execute(
                "INSERT INTO llm_requests (ts, email, path, kind, model, machine, status, http_status,"
                " duration_ms, prompt_tokens, completion_tokens, error) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (time.time(), email, path, kind, model, machine_for(url, response), status, http_status,
                 int((time.monotonic() - started) * 1000), usage.get("prompt_tokens"),
                 usage.get("completion_tokens"), str(error)[:300] if error else None))
            if random.random() < 0.002:
                con.execute("DELETE FROM llm_requests WHERE ts < ?", (time.time() - KEEP_DAYS * 86400,))
            con.commit()
        finally:
            con.close()
    except Exception as exc:
        logger.debug("request log write failed: %s", exc)


def query(since=None, email=None, machine=None, status=None, limit=200):
    """Newest-first rows plus per-machine / per-user counts over the same filter."""
    where, args = ["ts >= ?"], [since if since is not None else time.time() - 86400]
    for col, val in (("email", email), ("machine", machine), ("status", status)):
        if val:
            where.append(f"{col} = ?")
            args.append(val)
    cond = " AND ".join(where)
    con = _connect()
    con.row_factory = sqlite3.Row
    try:
        rows = [dict(r) for r in con.execute(
            f"SELECT * FROM llm_requests WHERE {cond} ORDER BY ts DESC LIMIT ?", (*args, limit))]
        by_machine = [dict(r) for r in con.execute(
            f"SELECT machine, COUNT(*) AS requests, SUM(status='error') AS errors,"
            f" CAST(AVG(duration_ms) AS INTEGER) AS avg_ms FROM llm_requests WHERE {cond}"
            f" GROUP BY machine ORDER BY requests DESC", args)]
        by_user = [dict(r) for r in con.execute(
            f"SELECT email, COUNT(*) AS requests FROM llm_requests WHERE {cond}"
            f" GROUP BY email ORDER BY requests DESC LIMIT 50", args)]
        total = con.execute(f"SELECT COUNT(*) FROM llm_requests WHERE {cond}", args).fetchone()[0]
        users = [r[0] for r in con.execute("SELECT DISTINCT email FROM llm_requests ORDER BY email")]
        machines = [r[0] for r in con.execute("SELECT DISTINCT machine FROM llm_requests ORDER BY machine")]
    finally:
        con.close()
    return {"rows": rows, "total": total, "by_machine": by_machine, "by_user": by_user,
            "users": users, "machines": machines}


def health():
    import requests
    out = []
    for machine, service, url in HEALTH_CHECKS:
        t0 = time.monotonic()
        try:
            ok = requests.get(url, timeout=2).status_code == 200
        except Exception:
            ok = False
        out.append({"machine": machine, "service": service, "up": ok,
                    "ms": int((time.monotonic() - t0) * 1000)})
    return out
