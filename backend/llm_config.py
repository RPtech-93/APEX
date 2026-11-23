"""Single source of truth for every LLM / OCR setting (values come from .env).

Switch the whole backend between Ollama and vLLM with LLM_BACKEND:

    LLM_BACKEND=ollama   (default) — exactly the pre-2026-10-07 behaviour
    LLM_BACKEND=vllm     — OpenAI-compatible /v1/chat/completions on VLLM_BASE_URL

Nothing else in the codebase should read these env vars or hardcode a model
name / URL; import from here instead. (This lives at backend/llm_config.py,
not backend/config/llm.py, because a `config/` package would shadow the
existing backend/config.py module that app.py imports.)
"""
import os

from dotenv import load_dotenv

load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))


def _int(name, default):
    try:
        return int(os.getenv(name, "") or default)
    except ValueError:
        return default


def _list(name, default):
    raw = os.getenv(name, "")
    items = [x.strip() for x in raw.split(",") if x.strip()]
    return items or list(default)


# ── Backend switch ───────────────────────────────────────────────────────────
LLM_BACKEND = (os.getenv("LLM_BACKEND", "ollama") or "ollama").strip().lower()
if LLM_BACKEND not in ("ollama", "vllm"):
    raise ValueError(f"LLM_BACKEND must be 'ollama' or 'vllm', got {LLM_BACKEND!r}")
IS_VLLM = LLM_BACKEND == "vllm"

# ── Ollama ───────────────────────────────────────────────────────────────────
# Chat endpoint (normally the load balancer, ~/ollama_lb.py on :11500).
OLLAMA_API_URL = os.getenv("OLLAMA_API_URL", "http://localhost:11434/api/chat")
OLLAMA_BASE = OLLAMA_API_URL.replace("/api/chat", "")
# /assistant/models asks this DGX's Ollama directly, not the load balancer.
OLLAMA_STATUS_URL = os.getenv("OLLAMA_STATUS_URL", "http://localhost:11434")

# ── vLLM (OpenAI-compatible) ─────────────────────────────────────────────────
# Base URL WITHOUT /v1 — normally the vLLM load balancer (second ollama_lb.py
# instance, PM2 "vllm-lb"), or one vLLM server directly while testing.
VLLM_BASE_URL = os.getenv("VLLM_BASE_URL", "http://127.0.0.1:11501").rstrip("/")
VLLM_API_KEY = os.getenv("VLLM_API_KEY", "")
# Where agent tool-calling requests go (needs vLLM started with
# --enable-auto-tool-choice --tool-call-parser qwen3_coder). Defaults to the
# load balancer; point it at one Spark while only that one has tool calling on.
VLLM_TOOLS_BASE_URL = os.getenv("VLLM_TOOLS_BASE_URL", VLLM_BASE_URL).rstrip("/")

# Context window every model is used with (Ollama num_ctx / vLLM --max-model-len).
LLM_CONTEXT_TOKENS = _int("LLM_CONTEXT_TOKENS", 32768)

# ── Model names (Ollama tags; vLLM serves qwen3-coder under the same name via
#    --served-model-name qwen3-coder:30b) ─────────────────────────────────────
DEFAULT_MODEL = os.getenv("OLLAMA_MODEL", "qwen3-coder:30b")     # fallback for unknown/missing picks
FAST_MODEL = os.getenv("APEX_FAST_MODEL", "mistral:7b")           # "Apex Flash"
CODER_MODEL = os.getenv("APEX_CODER_MODEL", "qwen3-coder:30b")
SMART_MODEL = os.getenv("APEX_SMART_MODEL", "qwen3-coder:30b")    # was qwen2.5:72b, see assistant.py
ALLOWED_MODELS = {CODER_MODEL, FAST_MODEL}
WARMUP_MODELS = (FAST_MODEL, CODER_MODEL)
SAP_SQL_MODEL = os.getenv("SAP_SQL_MODEL", CODER_MODEL)
EXTRACTION_MODEL = CODER_MODEL      # PDF extractor: PO/MO/custom extraction
SUGGEST_MODEL = FAST_MODEL          # PDF extractor: field suggestion / NL parsing
INVENTORY_DETECT_MODEL = FAST_MODEL
INVENTORY_SUMMARY_MODEL = CODER_MODEL

# vLLM applies the model's generation_config.json defaults to any sampling
# param a request leaves out (qwen3-coder: temperature 0.7, top_k 20, top_p 0.8,
# repetition_penalty 1.05 — the same values Ollama's qwen3-coder Modelfile uses).
# So temperature is always sent explicitly (callers that set none get this,
# = what they got on Ollama), and "precise" calls (extraction, finance/document
# answers, SAP SQL) send repetition_penalty=1.0 so copying figures from the
# source is never penalised.
VLLM_DEFAULT_TEMPERATURE = float(os.getenv("VLLM_DEFAULT_TEMPERATURE", "0.7"))
VLLM_PRECISE_REPETITION_PENALTY = float(os.getenv("VLLM_PRECISE_REPETITION_PENALTY", "1.0"))

# On vLLM only qwen3-coder is served, so every other name ("Apex Flash" =
# mistral:7b, and whatever "auto" picks) is routed to it.
# Format: "from=to,from2=to2".
VLLM_MODEL_ALIASES = dict(
    pair.split("=", 1) for pair in _list("VLLM_MODEL_ALIASES", [f"{FAST_MODEL}={CODER_MODEL}"]) if "=" in pair
)

# ── OCR (Unlimited-OCR on vLLM) ──────────────────────────────────────────────
# Comma-separated list of /v1/chat/completions URLs, one per OCR container.
# A scanned PDF's pages are spread across all of them; a page whose endpoint
# fails is retried on the next one. UNLIMITED_OCR_URL is the old single-URL name.
OCR_ENDPOINTS = _list("OCR_ENDPOINTS", [os.getenv("UNLIMITED_OCR_URL", "http://localhost:8000/v1/chat/completions")])
OCR_MODEL = os.getenv("OCR_MODEL", "baidu/Unlimited-OCR")
OCR_WORKERS_PER_ENDPOINT = _int("OCR_WORKERS_PER_ENDPOINT", 8)
OCR_ENDPOINT_COOLDOWN = _int("OCR_ENDPOINT_COOLDOWN", 60)   # seconds a failed endpoint is skipped

# ── Generation queue (services/gen_queue.py) ─────────────────────────────────
MAX_ACTIVE_GENERATIONS = _int("APEX_MAX_ACTIVE_GENERATIONS", 8)
MAX_GENERATIONS_PER_USER = _int("APEX_MAX_GENERATIONS_PER_USER", 1)
QUEUE_MAX_WAIT = _int("APEX_QUEUE_MAX_WAIT", 600)


def summary() -> dict:
    """What the running backend is configured to use (logged at startup)."""
    return {
        "backend": LLM_BACKEND,
        "url": VLLM_BASE_URL if IS_VLLM else OLLAMA_API_URL,
        "context": LLM_CONTEXT_TOKENS,
        "aliases": VLLM_MODEL_ALIASES if IS_VLLM else {},
        "ocr_endpoints": OCR_ENDPOINTS,
        "max_active": MAX_ACTIVE_GENERATIONS,
    }
