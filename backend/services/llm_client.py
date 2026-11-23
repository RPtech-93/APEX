"""The one place that talks to the LLM server. Every model call in the backend
goes through here, so switching LLM_BACKEND (llm_config.py) moves all of them.

Callers keep speaking Ollama terms — `options` ({"num_ctx", "num_predict",
"temperature", ...}), `keep_alive`, Ollama-style `messages` —
and get Ollama-shaped results back:

    chat(...)        -> {"message": {"content": str}, "done_reason": ...}
    stream_chat(...) -> iterator of {"message": {"content": tok}, "done": bool, "done_reason": ...}

On LLM_BACKEND=ollama the request body is built exactly as the call sites used
to build it (same keys, same values) and POSTed to OLLAMA_API_URL.

On LLM_BACKEND=vllm it becomes POST {VLLM_BASE_URL}/v1/chat/completions:
num_predict -> max_tokens, temperature/top_p/top_k/seed passed through,
num_ctx / keep_alive / repeat_penalty dropped (see _vllm_body), the model name
routed through VLLM_MODEL_ALIASES, `json_schema` sent as response_format, and
the OpenAI SSE stream translated back into Ollama-shaped chunks.
"""
import json
import logging
import time

import requests

import llm_config as cfg
from services import request_log

logger = logging.getLogger("apex.llm")

_OMIT = object()

# vLLM rejects (HTTP 400) a request whose prompt + max_tokens exceeds the context
# window, where Ollama silently truncated. These keep us inside it.
_CHARS_PER_TOKEN_SAFE = 2.5     # pessimistic estimate; only decides whether to ask /tokenize
_MIN_OUTPUT_TOKENS = 1024       # never squeeze the answer below this — shrink the prompt instead
_TRUNCATION_NOTE = "\n\n[... content truncated to fit the model's context window ...]"


# ── Model routing ────────────────────────────────────────────────────────────
def route_model(model):
    """The model name actually sent to the server. On vLLM, names it doesn't
    serve (e.g. mistral:7b = "Apex Flash") are aliased to qwen3-coder."""
    if cfg.IS_VLLM and model:
        return cfg.VLLM_MODEL_ALIASES.get(model, model)
    return model


def backend_name():
    return cfg.LLM_BACKEND


# ── Request building ─────────────────────────────────────────────────────────
def _ollama_body(model, messages, stream, options, keep_alive):
    body = {"model": model, "messages": messages, "stream": stream}
    if keep_alive is not _OMIT:
        body["keep_alive"] = keep_alive
    if options is not None:
        body["options"] = options
    return body


_TOOL_MSG_KEYS = ("tool_calls", "tool_call_id", "name")


def _vllm_messages(messages):
    out = []
    for m in messages:
        msg = {"role": m["role"], "content": m.get("content", "")}
        # agent loop messages (assistant tool_calls / role "tool" results); absent everywhere else
        for k in _TOOL_MSG_KEYS:
            if m.get(k):
                msg[k] = m[k]
        out.append(msg)
    return out


def _vllm_body(model, messages, stream, options, json_schema, schema_name, precise=False):
    o = options or {}
    body = {"model": route_model(model), "messages": _vllm_messages(messages), "stream": stream,
            "temperature": o.get("temperature", cfg.VLLM_DEFAULT_TEMPERATURE)}
    if o.get("num_predict") is not None and o["num_predict"] > 0:
        body["max_tokens"] = int(o["num_predict"])
    for k in ("top_p", "top_k", "seed", "stop"):
        if k in o:
            body[k] = o[k]
    # Not sent: num_ctx (fixed by --max-model-len), keep_alive (vLLM models are
    # always resident), Ollama's repeat_penalty/repeat_last_n — vLLM's
    # repetition_penalty applies over the WHOLE prompt (the uploaded document too),
    # so 1.2 would push the model away from copying figures exactly. Left out, the
    # server's generation_config default (1.05) applies; precise calls force 1.0.
    if precise:
        body["repetition_penalty"] = cfg.VLLM_PRECISE_REPETITION_PENALTY
    if json_schema is not None:
        body["response_format"] = {"type": "json_schema", "json_schema": {
            "name": schema_name or "response", "schema": json_schema, "strict": True}}
    if stream:
        body["stream_options"] = {"include_usage": True}
    return body


def _vllm_headers():
    return {"Authorization": f"Bearer {cfg.VLLM_API_KEY}"} if cfg.VLLM_API_KEY else {}


def _vllm_base():
    return cfg.VLLM_BASE_URL


# ── Context-window fitting (vLLM only) ───────────────────────────────────────
def _msg_chars(messages):
    n = 0
    for m in messages:
        c = m.get("content", "")
        n += len(c) if isinstance(c, str) else sum(len(p.get("text", "")) for p in c if isinstance(p, dict))
    return n


def _count_tokens(base, body):
    """Exact prompt token count via vLLM's /tokenize (applies the chat template)."""
    r = requests.post(f"{base}/tokenize", json={"model": body["model"], "messages": body["messages"]},
                      headers=_vllm_headers(), timeout=30)
    r.raise_for_status()
    return int(r.json()["count"])


def count_tokens(model, messages):
    """Prompt tokens for `messages` (chat template included). Exact via
    /tokenize on vLLM; a pessimistic chars-based estimate on Ollama or if
    /tokenize fails. Used by callers that must budget the context themselves
    (e.g. giving every uploaded file a fair share) instead of letting
    _fit_context cut the tail off."""
    if cfg.IS_VLLM:
        try:
            return _count_tokens(_vllm_base(), {"model": route_model(model), "messages": _vllm_messages(messages)})
        except Exception as exc:
            logger.warning("[LLM] /tokenize failed (%s) — estimating prompt size", exc)
    return int(_msg_chars(messages) / _CHARS_PER_TOKEN_SAFE)


def _fit_context(base, body, force=False):
    """Make prompt + max_tokens fit LLM_CONTEXT_TOKENS: lower max_tokens first,
    and if the prompt alone leaves less than _MIN_OUTPUT_TOKENS, cut the longest
    text message (that's the document/file context) from the end."""
    ctx = cfg.LLM_CONTEXT_TOKENS
    want = body.get("max_tokens")
    need = min(want, _MIN_OUTPUT_TOKENS) if want else _MIN_OUTPUT_TOKENS
    if not force and _msg_chars(body["messages"]) / _CHARS_PER_TOKEN_SAFE + (want or need) <= ctx * 0.95:
        return body
    for _ in range(4):
        chars = _msg_chars(body["messages"])
        try:
            n = _count_tokens(base, body)
        except Exception as exc:
            logger.warning("[LLM] /tokenize failed (%s) — estimating prompt size", exc)
            n = int(chars / _CHARS_PER_TOKEN_SAFE)
        room = ctx - n - 16
        if room >= need:
            if want and want > room:
                body["max_tokens"] = room
                logger.info("[LLM] prompt %d tok — max_tokens %d -> %d to fit %d context", n, want, room, ctx)
            return body
        # prompt too long: shorten the biggest plain-text message from the end
        texts = [i for i, m in enumerate(body["messages"]) if isinstance(m.get("content"), str)]
        if not texts:
            return body
        idx = max(texts, key=lambda i: len(body["messages"][i]["content"]))
        text = body["messages"][idx]["content"]
        excess_tokens = n - (ctx - need - 64)
        chars_per_token = chars / max(n, 1)
        # aim 3% under the target; the loop re-measures with /tokenize anyway
        keep = max(0, int((len(text) - excess_tokens * chars_per_token) * 0.97) - len(_TRUNCATION_NOTE))
        logger.warning("[LLM] prompt %d tok > %d context — truncating message %d from %d to %d chars",
                       n, ctx, idx, len(text), keep)
        body["messages"][idx] = dict(body["messages"][idx], content=text[:keep] + _TRUNCATION_NOTE)
    return body


def _is_context_error(resp):
    try:
        return resp.status_code == 400 and "context length" in resp.text.lower()
    except Exception:
        return False


# ── Request log (who / which DGX / how long) ────────────────────────────────
def _post(kind, model, url, **kw):
    """requests.post for a non-streaming call, written to the request log."""
    t0 = time.monotonic()
    try:
        res = requests.post(url, **kw)
    except Exception as e:
        request_log.record(kind, route_model(model), url, t0, status="error", error=e)
        raise
    usage = None
    try:
        data = res.json()
        usage = data.get("usage") or {"prompt_tokens": data.get("prompt_eval_count"),
                                      "completion_tokens": data.get("eval_count")}
    except Exception:
        pass
    request_log.record(kind, route_model(model), url, t0, response=res, usage=usage,
                       error=None if res.ok else res.text[:300])
    return res


def _post_stream(model, url, **kw):
    """requests.post(stream=True); returns (response, log) — the ChatStream logs it when it ends.
    A failed start is logged here."""
    t0 = time.monotonic()
    try:
        res = requests.post(url, stream=True, **kw)
    except Exception as e:
        request_log.record("stream", route_model(model), url, t0, status="error", error=e)
        raise
    if not res.ok:
        request_log.record("stream", route_model(model), url, t0, response=res, error=res.text[:300])
    return res, (route_model(model), url, t0)


# ── Non-streaming ────────────────────────────────────────────────────────────
# ── Today's date in every request ────────────────────────────────────────────
# The model's training data is older than today, so without this it answers "today" with
# 2024 dates. Built per request (never cached), prepended to the first system message.
def _with_date(messages, tools=None):
    from services.date_context import date_context_line
    line = date_context_line()
    if not any(((t or {}).get("function") or {}).get("name") == "resolve_period" for t in tools or []):
        # no resolve_period tool in this request: don't tell the model to call it
        line = line.split(" For 'today'")[0] + (" Work out 'today', 'yesterday', 'this month', 'this FY' "
                                                "etc. from this date.")
    msgs = list(messages or [])
    if msgs and msgs[0].get("role") == "system":
        msgs[0] = {**msgs[0], "content": f"{line}\n\n{msgs[0].get('content') or ''}"}
    else:
        msgs.insert(0, {"role": "system", "content": line})
    return msgs


def chat(model, messages, *, options=None, keep_alive=_OMIT, json_schema=None,
         schema_name=None, timeout=300, check=True, precise=False):
    """Blocking chat completion. Returns an Ollama-shaped dict:
    {"message": {"content": str}, "done_reason": "stop"|"length"|None}.

    json_schema  vLLM structured output (response_format json_schema) — the
                 server guarantees the reply parses as JSON matching it. Ignored on Ollama.
    check        raise on HTTP errors (some call sites historically didn't).
    precise      extraction / finance / data-grounded call: on vLLM send
                 repetition_penalty=1.0 (overrides generation_config's 1.05). Ignored on Ollama.
    """
    messages = _with_date(messages)
    if not cfg.IS_VLLM:
        res = _post("chat", model, cfg.OLLAMA_API_URL,
                    json=_ollama_body(model, messages, False, options, keep_alive), timeout=timeout)
        if check:
            res.raise_for_status()
        return res.json()

    base = _vllm_base()
    body = _fit_context(base, _vllm_body(model, messages, False, options, json_schema, schema_name, precise))
    res = _post("chat", model, f"{base}/v1/chat/completions", json=body, headers=_vllm_headers(), timeout=timeout)
    if _is_context_error(res):
        logger.warning("[LLM] context overflow from server, refitting: %s", res.text[:200])
        body = _fit_context(base, body, force=True)
        res = _post("chat", model, f"{base}/v1/chat/completions", json=body, headers=_vllm_headers(), timeout=timeout)
    if check:
        res.raise_for_status()
    data = res.json()
    if "choices" not in data:
        return {"message": {"content": ""}, "error": data.get("message") or data.get("error")}
    choice = data["choices"][0]
    return {"message": {"content": choice.get("message", {}).get("content") or ""},
            "done_reason": choice.get("finish_reason"), "usage": data.get("usage")}


def chat_tools(model, messages, tools, *, options=None, tool_choice="auto", timeout=300):
    """One agent step with function calling (vLLM only — Ollama raises).

    tools     OpenAI-style [{"type": "function", "function": {...}}]
    Returns {"content": str, "tool_calls": [{"id", "type", "function": {"name", "arguments": str}}],
             "finish_reason": str, "usage": dict}. Messages may carry tool_calls /
    role "tool" entries from earlier steps (passed through by _vllm_messages).
    """
    if not cfg.IS_VLLM:
        raise RuntimeError("tool calling needs LLM_BACKEND=vllm")
    messages = _with_date(messages, tools)
    base = cfg.VLLM_TOOLS_BASE_URL
    body = _vllm_body(model, messages, False, options, None, None, precise=True)
    body["tools"] = tools
    body["tool_choice"] = tool_choice
    body = _fit_context(base, body)
    res = _post("tools", model, f"{base}/v1/chat/completions", json=body, headers=_vllm_headers(), timeout=timeout)
    if res.status_code >= 400:
        raise RuntimeError(f"vLLM {res.status_code}: {res.text[:300]}")
    data = res.json()
    choice = data["choices"][0]
    msg = choice.get("message") or {}
    return {"content": msg.get("content") or "", "tool_calls": msg.get("tool_calls") or [],
            "finish_reason": choice.get("finish_reason"), "usage": data.get("usage")}


def chat_text(model, messages, **kw):
    """chat() returning just the reply text."""
    return chat(model, messages, **kw).get("message", {}).get("content", "")


# ── Streaming ────────────────────────────────────────────────────────────────
class ChatStream:
    """Iterate for Ollama-shaped chunks; close() drops the upstream HTTP
    connection, which makes both Ollama and vLLM abort the generation (through
    the load balancer too — it closes its upstream when we disconnect)."""

    def __init__(self, response, vllm, log=None):
        self._res = response
        self._vllm = vllm
        self.usage = None
        self._log = log        # (model, url, started) until written to the request log
        self._done = False     # the model sent its finish chunk

    def _finish(self, status, error=None):
        log, self._log = self._log, None
        if log:
            if status == "stopped" and self._done:
                status = "ok"      # caller stopped reading after the answer was complete
            request_log.record("stream", *log, response=self._res, status=status, usage=self.usage, error=error)

    def close(self):
        self._finish("stopped")
        try:
            self._res.close()
        except Exception:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def __iter__(self):
        try:
            for chunk in (self._iter_vllm() if self._vllm else self._iter_ollama()):
                if chunk.get("done"):
                    self._done = True
                yield chunk
        except GeneratorExit:
            self._finish("stopped")
            raise
        except Exception as e:
            self._finish("error", e)
            raise
        self._finish("ok")

    def _iter_ollama(self):
        for raw_line in self._res.iter_lines():
            if not raw_line:
                continue
            try:
                yield json.loads(raw_line)
            except Exception:
                continue

    def _iter_vllm(self):
        # The finish chunk is held until [DONE]: the usage chunk (for the request log)
        # comes right after it, and most callers stop reading at the first done chunk.
        finish = None
        for raw_line in self._res.iter_lines():
            if not raw_line or not raw_line.startswith(b"data:"):
                continue
            data = raw_line[5:].strip()
            if data == b"[DONE]":
                yield finish or {"message": {"content": ""}, "done": True, "done_reason": None}
                return
            try:
                ev = json.loads(data)
            except Exception:
                continue
            if ev.get("usage"):
                self.usage = ev["usage"]
            if ev.get("error") or ev.get("object") == "error":
                raise RuntimeError(f"vLLM stream error: {ev.get('error') or ev.get('message')}")
            for choice in ev.get("choices") or []:
                tok = (choice.get("delta") or {}).get("content") or ""
                reason = choice.get("finish_reason")
                if reason is not None:
                    finish = {"message": {"content": tok}, "done": True, "done_reason": reason}
                elif tok:
                    yield {"message": {"content": tok}, "done": False, "done_reason": None}
        if finish:
            yield finish


def stream_chat(model, messages, *, options=None, keep_alive=_OMIT, timeout=(10, 600), precise=False):
    """Start a streaming chat. Raises on connection/HTTP errors (like the old
    requests.post(...).raise_for_status()); returns a ChatStream."""
    messages = _with_date(messages)
    if not cfg.IS_VLLM:
        res, log = _post_stream(model, cfg.OLLAMA_API_URL,
                                json=_ollama_body(model, messages, True, options, keep_alive), timeout=timeout)
        res.raise_for_status()
        return ChatStream(res, vllm=False, log=log)

    base = _vllm_base()
    body = _fit_context(base, _vllm_body(model, messages, True, options, None, None, precise))
    res, log = _post_stream(model, f"{base}/v1/chat/completions", json=body, headers=_vllm_headers(),
                            timeout=timeout)
    if _is_context_error(res):
        logger.warning("[LLM] context overflow from server, refitting: %s", res.text[:200])
        res.close()
        body = _fit_context(base, body, force=True)
        res, log = _post_stream(model, f"{base}/v1/chat/completions", json=body, headers=_vllm_headers(),
                                timeout=timeout)
    res.raise_for_status()
    return ChatStream(res, vllm=True, log=log)


# ── Model status / warmup ────────────────────────────────────────────────────
def list_models():
    """[{"id", "size_gb", "loaded"}] for the models in ALLOWED_MODELS.
    Ollama: /api/tags + /api/ps on this DGX. vLLM: /v1/models — everything a
    vLLM server lists is loaded; aliased names (Apex Flash) are reported as
    loaded when their target is, so the model picker keeps working."""
    if not cfg.IS_VLLM:
        res = requests.get(f"{cfg.OLLAMA_STATUS_URL}/api/tags", timeout=5)
        models = [m for m in res.json().get("models", []) if m["name"] in cfg.ALLOWED_MODELS and m["name"] != cfg.FAST_MODEL]
        try:
            ps_res = requests.get(f"{cfg.OLLAMA_STATUS_URL}/api/ps", timeout=3)
            loaded = {m["name"] for m in ps_res.json().get("models", [])}
        except Exception:
            loaded = set()
        return [{"id": m["name"], "size_gb": round(m["size"] / 1e9, 1), "loaded": m["name"] in loaded}
                for m in models]

    res = requests.get(f"{cfg.VLLM_BASE_URL}/v1/models", headers=_vllm_headers(), timeout=5)
    res.raise_for_status()
    served = {m["id"] for m in res.json().get("data", [])}
    out = []
    for name in sorted(cfg.ALLOWED_MODELS - {cfg.FAST_MODEL}):   # "Apex Flash" hidden from the picker (2026-10-21)
        target = route_model(name)
        if name in served or target in served:
            out.append({"id": name, "size_gb": None, "loaded": target in served,
                        **({"alias_of": target} if target != name else {})})
    return out


def warmup(model):
    """Ollama: load the model and pin it (keep_alive -1). vLLM: models are
    always loaded — just confirm the server answers."""
    if not cfg.IS_VLLM:
        requests.post(f"{cfg.OLLAMA_BASE}/api/generate",
                      json={"model": model, "prompt": "hi", "keep_alive": -1, "stream": False,
                            "options": {"num_ctx": cfg.LLM_CONTEXT_TOKENS}},
                      timeout=300)
        return
    res = requests.get(f"{cfg.VLLM_BASE_URL}/v1/models", headers=_vllm_headers(), timeout=30)
    res.raise_for_status()
    served = {m["id"] for m in res.json().get("data", [])}
    if route_model(model) not in served:
        raise RuntimeError(f"{route_model(model)} not served by {cfg.VLLM_BASE_URL} (has {sorted(served)})")
