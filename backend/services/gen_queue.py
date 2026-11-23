"""Admission queue for LLM generations, shared by every gunicorn worker via Redis.

Ollama will accept any number of requests and silently queue the excess behind
the ones it is running, with no signal to the user and while each waiting
request still pins a gunicorn thread. This puts an explicit, fair (FIFO) gate in
front of it instead:

  * at most APEX_MAX_ACTIVE_GENERATIONS generations run at once (default 8 =
    2 Sparks x OLLAMA_NUM_PARALLEL 4); everyone else waits in line and is told
    their position ("you're #3 in line"),
  * each user may have at most APEX_MAX_GENERATIONS_PER_USER running or queued
    (default 1) — a second tab/message waits briefly for the first to finish
    (covers Stop -> resend), then gets a clear message instead of piling on,
  * slots are heartbeated; a request whose worker crashed or whose client went
    away is purged after STALE_AFTER seconds so it can't wedge the queue.

Usage inside an SSE generator:

    slot = yield from gen_queue.wait_for_slot(email, step_fn)
    if slot is None:
        return                     # an error event was already yielded
    try:
        ...generate...
    finally:
        slot.release()

If Redis is unavailable the gate fails open (no queueing) rather than blocking chat.
"""
import json
import logging
import os
import threading
import time
import uuid

logger = logging.getLogger("apex.gen_queue")

import llm_config

MAX_ACTIVE      = llm_config.MAX_ACTIVE_GENERATIONS
MAX_PER_USER    = llm_config.MAX_GENERATIONS_PER_USER
MAX_QUEUE_WAIT  = llm_config.QUEUE_MAX_WAIT   # seconds in line before giving up
USER_WAIT       = 15     # seconds a user's extra request waits for their previous one
STALE_AFTER     = 30     # seconds without a heartbeat before a slot/waiter is purged
MAX_HOLD        = 1800   # a slot stops heartbeating after this long, so a leaked one self-expires
POLL_EVERY      = 0.5
KEEPALIVE_EVERY = 2.0    # SSE comment while waiting — also how a Stop is noticed

K_WAIT   = "genq:waiting"   # zset id -> enqueue time (FIFO order)
K_WAITHB = "genq:wait_hb"   # zset id -> last heartbeat of a waiter
K_ACTIVE = "genq:active"    # zset id -> last heartbeat of a running generation
K_OWNER  = "genq:owner"     # hash id -> user email

_PURGE = """
local cutoff = tonumber(ARGV[1])
for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[3], '-inf', cutoff)) do
  redis.call('ZREM', KEYS[3], id); redis.call('HDEL', KEYS[4], id)
end
for _, id in ipairs(redis.call('ZRANGEBYSCORE', KEYS[2], '-inf', cutoff)) do
  redis.call('ZREM', KEYS[1], id); redis.call('ZREM', KEYS[2], id); redis.call('HDEL', KEYS[4], id)
end
"""

# Join the line unless this user already has MAX_PER_USER requests running/queued.
# Returns 1 = joined, 0 = user is at their limit.
_JOIN = _PURGE + """
local id, now, email, per_user = ARGV[2], tonumber(ARGV[3]), ARGV[4], tonumber(ARGV[5])
local mine = 0
for _, owner in ipairs(redis.call('HVALS', KEYS[4])) do
  if owner == email then mine = mine + 1 end
end
if mine >= per_user then return 0 end
redis.call('ZADD', KEYS[1], now, id)
redis.call('ZADD', KEYS[2], now, id)
redis.call('HSET', KEYS[4], id, email)
return 1
"""

# Returns 0 = admitted (moved to active), N > 0 = current position in line,
# -1 = no longer in the queue (purged as stale).
_ADMIT = _PURGE + """
local id, now, max_active = ARGV[2], tonumber(ARGV[3]), tonumber(ARGV[4])
local rank = redis.call('ZRANK', KEYS[1], id)
if not rank then return -1 end
redis.call('ZADD', KEYS[2], now, id)
local free = max_active - redis.call('ZCARD', KEYS[3])
if rank < free then
  redis.call('ZREM', KEYS[1], id); redis.call('ZREM', KEYS[2], id)
  redis.call('ZADD', KEYS[3], now, id)
  return 0
end
return rank - math.max(free, 0) + 1
"""

_KEYS = [K_WAIT, K_WAITHB, K_ACTIVE, K_OWNER]
_scripts = {}


def _redis():
    try:
        import extensions
        rc = extensions.redis_client
        if rc is not None and rc.enabled:
            return rc.client
    except Exception:
        pass
    return None


def _script(r, name, src):
    s = _scripts.get(name)
    if s is None:
        s = _scripts[name] = r.register_script(src)
    return s


class Slot:
    """A held generation slot. Heartbeats itself from a daemon thread so a long
    prompt-eval with no streamed chunks doesn't get it purged as stale."""

    def __init__(self, r, sid):
        self._r, self.id = r, sid
        self._stop = threading.Event()
        if r is not None:
            threading.Thread(target=self._beat, daemon=True, name=f"genq-hb-{sid[:6]}").start()

    def _beat(self):
        until = time.monotonic() + MAX_HOLD
        while not self._stop.wait(STALE_AFTER / 3) and time.monotonic() < until:
            try:
                self._r.zadd(K_ACTIVE, {self.id: time.time()}, xx=True)
            except Exception:
                pass

    def release(self):
        if self._stop.is_set():
            return
        self._stop.set()
        _remove(self._r, self.id)


def _remove(r, sid):
    if r is None:
        return
    try:
        p = r.pipeline()
        p.zrem(K_WAIT, sid).zrem(K_WAITHB, sid).zrem(K_ACTIVE, sid).hdel(K_OWNER, sid)
        p.execute()
    except Exception as exc:
        logger.warning("[GenQueue] release failed for %s: %s", sid, exc)


def _sse_error(msg):
    return f"data: {json.dumps({'error': msg})}\n\n"


def wait_for_slot(email, step_fn):
    """Generator. Yields SSE text (queue-position steps + keepalives) while waiting,
    and returns a Slot once admitted, or None after yielding an error event.
    step_fn(label) -> SSE string, so each route keeps its own event format."""
    r = _redis()
    if r is None:
        return Slot(None, "noredis")
    sid = uuid.uuid4().hex
    email = email or "anon"
    admitted = False
    try:
        join = _script(r, "join", _JOIN)
        admit = _script(r, "admit", _ADMIT)

        # 1) per-user limit — wait briefly for this user's previous request
        start, last_ka, told = time.monotonic(), time.monotonic(), False
        while not join(keys=_KEYS, args=[time.time() - STALE_AFTER, sid, time.time(), email, MAX_PER_USER]):
            if time.monotonic() - start > USER_WAIT:
                logger.info("[GenQueue] %s rejected — already at %d active request(s)", email, MAX_PER_USER)
                yield _sse_error("You already have a response being generated (in this or another chat/tab). "
                                 "Please wait for it to finish, or press Stop on it, then try again.")
                return None
            if not told:
                yield step_fn("Waiting for your previous response to finish…")
                told = True
            elif time.monotonic() - last_ka >= KEEPALIVE_EVERY:
                yield ": hb\n\n"
                last_ka = time.monotonic()
            time.sleep(POLL_EVERY)

        # 2) global FIFO line
        start, last_ka, last_pos = time.monotonic(), time.monotonic(), None
        while True:
            pos = admit(keys=_KEYS, args=[time.time() - STALE_AFTER, sid, time.time(), MAX_ACTIVE])
            if pos == 0:
                admitted = True
                if last_pos is not None:
                    logger.info("[GenQueue] %s admitted after %.1fs in line", email, time.monotonic() - start)
                return Slot(r, sid)
            if pos < 0:
                # purged as stale (e.g. Redis hiccup) — rejoin at the back rather than fail
                join(keys=_KEYS, args=[time.time() - STALE_AFTER, sid, time.time(), email, MAX_PER_USER + 1])
                continue
            if time.monotonic() - start > MAX_QUEUE_WAIT:
                logger.warning("[GenQueue] %s gave up after %ss in line (pos %s)", email, MAX_QUEUE_WAIT, pos)
                yield _sse_error("Apex is very busy right now and your request waited too long in line. "
                                 "Please try again in a few minutes.")
                return None
            if pos != last_pos:
                if last_pos is None:
                    logger.info("[GenQueue] %s queued at position %d", email, pos)
                yield step_fn(f"⏳ Apex is busy — you're #{pos} in line. Your answer will start automatically…")
                last_pos = pos
                last_ka = time.monotonic()
            elif time.monotonic() - last_ka >= KEEPALIVE_EVERY:
                yield ": hb\n\n"
                last_ka = time.monotonic()
            time.sleep(POLL_EVERY)
    except GeneratorExit:
        raise
    except Exception as exc:
        logger.warning("[GenQueue] Redis error, letting request through: %s", exc)
        return Slot(None, "noredis")
    finally:
        # left the line without being admitted (client Stop/disconnect, timeout, limit) — drop our entry
        if not admitted:
            _remove(r, sid)


def snapshot():
    """Current queue state, for the admin/health view."""
    r = _redis()
    if r is None:
        return {"enabled": False}
    try:
        return {"enabled": True, "active": r.zcard(K_ACTIVE), "waiting": r.zcard(K_WAIT),
                "max_active": MAX_ACTIVE, "max_per_user": MAX_PER_USER}
    except Exception as exc:
        return {"enabled": False, "error": str(exc)}


def queued(gen, email, step_fn):
    """Run generator `gen` only once a slot is held, releasing it however `gen`
    ends (finished, error, or client Stop/disconnect closing this generator)."""
    slot = yield from wait_for_slot(email, step_fn)
    if slot is None:
        return
    try:
        yield from gen
    finally:
        slot.release()
