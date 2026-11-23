"""Background runner for agents: timed schedules + event triggers, on a Redis queue.

Producers (any gunicorn worker or the worker itself) push jobs:
    enqueue_job(agent_id, job_id, trigger="manual")   "Run now"
    emit_event("stock.refreshed", {"brand": "ASU"})   every agent job with on: stock.refreshed
The scheduler (inside the worker process) pushes schedule jobs when they are due.

One consumer process, agent_worker.py (pm2 "apex-<env>-agent-worker"), pops jobs and
runs them through the agent engine as the job's run_as user (that user must be allowed
to use the agent). The result is stored as an agent report (shown in Apex) and, if the
job has email_to, an email DRAFT is added to Approvals — nothing is sent automatically.

Redis keys live under apex:<env>:agents:* (staging also uses its own Redis db).
A schedule fires at most once per day: SET NX on apex:<env>:agents:fired:<agent>:<job>:<date>.
If the worker was down at the scheduled time it still runs the job within GRACE_MINUTES.

Retries (max MAX_RETRIES per job):
- interrupted: a job is moved queue -> processing while it runs (BRPOPLPUSH). If the worker
  dies mid-run, the item is still in processing; on the next start it is queued again.
- failed: the agent run ended with status "error" (e.g. vLLM down) -> retried after RETRY_DELAY s.
After the last attempt a "did not finish" report is stored so nobody waits for nothing.
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import redis

from services import agent_engine, agent_policy, agent_store, agents

logger = logging.getLogger("apex.agent_runner")

IST = ZoneInfo("Asia/Kolkata")
GRACE_MINUTES = 60
_ENV = os.getenv("APEX_ENV") or ("staging" if "apex-staging" in os.path.abspath(__file__) else "production")
PREFIX = f"apex:{_ENV}:agents"
QUEUE = f"{PREFIX}:queue"
PROCESSING = f"{PREFIX}:processing"
RETRY = f"{PREFIX}:retry"                  # sorted set: item -> time it may run again
HEARTBEAT = f"{PREFIX}:worker_heartbeat"
MAX_RETRIES = 2
RETRY_DELAY = 60
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_redis = None


def r():
    global _redis
    if _redis is None:
        _redis = redis.StrictRedis(host=os.getenv("REDIS_HOST", "localhost"), port=int(os.getenv("REDIS_PORT", "6379")),
                                   db=int(os.getenv("REDIS_DB", "0")), decode_responses=True, socket_timeout=30)
    return _redis


# ── producers ────────────────────────────────────────────────────────────────
def _find_job(agent, job_id):
    return next((j for j in agent["schedules"] + agent["events"] if j["id"] == job_id), None)


def enqueue_job(agent_id, job_id, trigger="manual", data=None, requested_by=None) -> str:
    item = {"qid": uuid.uuid4().hex[:12], "agent_id": agent_id, "job_id": job_id, "trigger": trigger,
            "data": data or {}, "requested_by": requested_by, "queued_at": time.time(), "attempt": 1}
    r().lpush(QUEUE, json.dumps(item))
    logger.info("[Runner] queued %s/%s (%s)", agent_id, job_id, trigger)
    return item["qid"]


def emit_event(name, data=None, requested_by=None) -> list[str]:
    """Queue every enabled event job listening for `name`. Returns the queue ids."""
    qids = []
    for a in agents.all_agents():
        if not a["enabled"]:
            continue
        for j in a["events"]:
            if j["enabled"] and j["on"] == name:
                qids.append(enqueue_job(a["id"], j["id"], "event", data, requested_by))
    return qids


def status() -> dict:
    hb = r().get(HEARTBEAT)
    return {"env": _ENV, "queue_length": r().llen(QUEUE), "running": r().llen(PROCESSING),
            "waiting_retry": r().zcard(RETRY),
            "worker_alive": bool(hb and time.time() - float(hb) < 90),
            "worker_heartbeat": float(hb) if hb else None}


# ── scheduler ────────────────────────────────────────────────────────────────
def due_schedules(now: datetime | None = None):
    """(agent, job, date) for schedules whose time has come today (within the grace window)."""
    now = now or datetime.now(tz=IST)
    out = []
    for a in agents.all_agents():
        if not a["enabled"]:
            continue
        for j in a["schedules"]:
            if not j["enabled"] or _DAYS[now.weekday()] not in j["days"]:
                continue
            hh, mm = (int(x) for x in j["at"].split(":"))
            at = now.replace(hour=hh, minute=mm, second=0, microsecond=0)
            if at <= now < at + timedelta(minutes=GRACE_MINUTES):
                out.append((a, j, now.date().isoformat()))
    return out


def scheduler_tick(now=None):
    for a, j, day in due_schedules(now):
        if r().set(f"{PREFIX}:fired:{a['id']}:{j['id']}:{day}", str(time.time()), nx=True, ex=3 * 86400):
            enqueue_job(a["id"], j["id"], "schedule")


# ── retries ──────────────────────────────────────────────────────────────────
def _retry_or_give_up(item, reason, delay):
    """Queue the next attempt, or store a final 'did not finish' report."""
    if item.get("attempt", 1) <= MAX_RETRIES:
        nxt = dict(item, attempt=item.get("attempt", 1) + 1, last_error=reason)
        r().zadd(RETRY, {json.dumps(nxt): time.time() + delay})
        logger.warning("[Runner] %s/%s attempt %d %s — retry %d/%d in %ds", item["agent_id"], item["job_id"],
                       item.get("attempt", 1), reason, nxt["attempt"] - 1, MAX_RETRIES, delay)
        return
    logger.error("[Runner] %s/%s gave up after %d attempts (%s)", item["agent_id"], item["job_id"],
                 item.get("attempt", 1), reason)
    agent = agents.get_agent(item["agent_id"])
    name = agent["name"] if agent else item["agent_id"]
    agent_store.add_report(item["agent_id"], None, item["job_id"], f"{name}: {item['job_id']} did not finish",
                           f"The job was tried {item.get('attempt', 1)} times and did not finish ({reason}). "
                           "Nothing was sent. If this keeps happening, tell the Apex team.")


def recover_interrupted():
    """At worker start: jobs left in processing were interrupted by a crash / restart."""
    while True:
        raw = r().rpoplpush(PROCESSING, f"{PREFIX}:recovering")
        if raw is None:
            break
        try:
            _retry_or_give_up(json.loads(raw), "interrupted (worker stopped mid-run)", 0)
        finally:
            r().lrem(f"{PREFIX}:recovering", 1, raw)


def release_due_retries():
    for raw in r().zrangebyscore(RETRY, 0, time.time()):
        if r().zrem(RETRY, raw):            # only one releaser wins
            r().lpush(QUEUE, raw)


# ── consumer ─────────────────────────────────────────────────────────────────
class _Blank(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def _automatic_note(job, trigger):
    return (f"This is an automatic {trigger} run (job '{job['id']}'); nobody is chatting with you and "
            "nobody can answer questions. Do the whole task with your tools and write the finished report. "
            "Do not propose emails yourself — the system turns your report into an email draft if needed.")


def run_job(item) -> dict:
    """Run one queued job. Never raises; returns a short summary for the log."""
    agent = agents.get_agent(item["agent_id"])
    job = _find_job(agent, item["job_id"]) if agent else None
    if not agent or not job:
        logger.error("[Runner] unknown or disabled job %s/%s — dropped", item["agent_id"], item["job_id"])
        return {"ok": False, "why": "unknown job"}
    if not agents.get_agent_for(job["run_as"], agent["id"]):
        msg = f"run_as {job['run_as']} may not use agent {agent['id']} (inactive user or not in its teams)"
        logger.error("[Runner] %s", msg)
        agent_store.add_report(agent["id"], None, job["id"], f"{agent['name']}: {job['id']} did not run", msg)
        return {"ok": False, "why": msg}

    prompt = job["prompt"].format_map(_Blank({k: str(v) for k, v in (item.get("data") or {}).items()})) \
        if item["trigger"] == "event" else job["prompt"]
    # The tools must not see more than run_as may see; the report audience is the agent's
    # users, so the agent itself must stay limited to people allowed that data.
    ev = agent_engine.run_to_end(agent, job["run_as"], prompt, trigger=item["trigger"],
                                 extra_system=_automatic_note(job, item["trigger"]))
    stamp = datetime.now(tz=IST).strftime("%d %b %Y %H:%M")
    title = f"{agent['name']}: {job['id']} — {stamp}"
    ok = ev and ev["status"] in ("done", "step_limit")
    if not ok and item.get("attempt", 1) <= MAX_RETRIES:
        # transient failure (model server down, tool API timeout): try again later, no report yet
        _retry_or_give_up(item, f"run {ev and ev['run_id'][:8]} ended with an error", RETRY_DELAY)
        return {"ok": False, "retry": True}
    body = ev["text"] if ev else "No answer."
    rid = agent_store.add_report(agent["id"], ev and ev["run_id"], job["id"], title, body)
    approval = None
    if ok and job["email_to"]:
        try:
            approval = agent_store.add_approval(
                agent["id"], ev["run_id"], job["run_as"], "email", f"Email: {title}",
                {"to": job["email_to"], "subject": title,
                 "body": body + "\n\n(Prepared automatically by Apex; approved by a person before sending.)"})
        except agent_policy.PolicyError as exc:      # outside address in email_to: report kept, no email
            logger.error("[Runner] %s/%s email draft refused: %s", agent["id"], job["id"], exc)
    logger.info("[Runner] %s/%s %s -> report %s%s", agent["id"], job["id"], ev and ev["status"], rid,
                f", draft {approval}" if approval else "")
    return {"ok": bool(ok), "report": rid, "approval": approval}


def work_forever(poll_seconds=5, tick_seconds=20):
    logger.info("[Runner] worker started (env=%s, queue=%s)", _ENV, QUEUE)
    recover_interrupted()
    last_tick = 0.0
    while True:
        try:
            now = time.time()
            r().set(HEARTBEAT, str(now), ex=300)
            release_due_retries()
            if now - last_tick >= tick_seconds:
                scheduler_tick()
                last_tick = now
            raw = r().brpoplpush(QUEUE, PROCESSING, timeout=poll_seconds)
            if raw:
                # No `finally` here on purpose: if the process is stopped mid-job (pm2 restart =
                # SIGINT -> KeyboardInterrupt, or a kill), the item must STAY in processing so
                # recover_interrupted() re-queues it on the next start.
                item = json.loads(raw)
                t0 = time.time()
                try:
                    res = run_job(item)
                except Exception as exc:
                    logger.exception("[Runner] job %s crashed", item.get("qid"))
                    _retry_or_give_up(item, f"crashed: {type(exc).__name__}", RETRY_DELAY)
                    res = {"ok": False, "retry": True}
                r().lrem(PROCESSING, 1, raw)
                logger.info("[Runner] job %s (attempt %d) done in %.1fs: %s", item.get("qid"),
                            item.get("attempt", 1), time.time() - t0, res)
        except redis.exceptions.ConnectionError as exc:
            logger.error("[Runner] Redis unavailable: %s — retrying in 10s", exc)
            time.sleep(10)
        except Exception:
            logger.exception("[Runner] loop error")
            time.sleep(2)
