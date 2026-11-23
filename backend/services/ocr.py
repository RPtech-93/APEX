"""Shared OCR fallback for scanned/image-only PDFs.

Pipeline: Unlimited-OCR (primary, GPU, via vLLM at OCR_ENDPOINTS) ->
PaddleOCR (fallback, CPU, isolated `ocr-venv` subprocess). PaddleOCR is the
last engine in the chain, so its result is returned regardless of confidence
once reached — CONFIDENCE_THRESHOLD is still reported to the caller (and used
by validate_pan's needs_review flag) but no longer gates a further fallback.

Used whenever a text-layer extractor (pdfplumber/PyMuPDF) comes back empty or
near-empty, which usually means the PDF is a scan or photo rather than a
text-based document."""
import base64
import io
import itertools
import json
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
import requests as _requests
import bs4

logger = logging.getLogger("apex.ocr")
import llm_config
from services import request_log

# One /v1/chat/completions URL per Unlimited-OCR container (llm_config.OCR_ENDPOINTS).
# A document's pages are dealt round-robin across them; a page whose endpoint
# fails is retried on the next one, and the failed endpoint is skipped for
# OCR_ENDPOINT_COOLDOWN seconds so later pages don't keep waiting on it.
OCR_ENDPOINTS = llm_config.OCR_ENDPOINTS
UNLIMITED_OCR_URL = OCR_ENDPOINTS[0]   # legacy name
_down_until = {}
_down_lock = threading.Lock()
_OCR_MAX_TOKENS = 8192
# Several files are OCR'd at once, so the round-robin counter and the in-flight
# cap are process-wide: pages from all concurrent documents are dealt evenly
# across the endpoints, and at most OCR_WORKERS_PER_ENDPOINT pages per endpoint
# are in flight (the rest wait here instead of piling up on the OCR servers).
_rr_counter = itertools.count()
_inflight = threading.BoundedSemaphore(max(1, llm_config.OCR_WORKERS_PER_ENDPOINT * len(llm_config.OCR_ENDPOINTS)))

CONFIDENCE_THRESHOLD = 0.75

_BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OCR_VENV_PYTHON = os.path.join(_BACKEND_DIR, "ocr-venv", "bin", "python")
PADDLE_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "paddle_ocr_worker.py")


def _pdf_to_images(src, zoom: float = 4.0, max_pages: int = None):
    """Render pages of a PDF to PIL Images via PyMuPDF.

    `src` may be a file path (str) or raw PDF bytes.
    `max_pages` caps how many pages are rendered (None = all).
    Use zoom=2.0 for large multi-page PDFs to keep image sizes manageable;
    zoom=4.0 is retained for short documents where quality matters most."""
    import fitz
    from PIL import Image
    doc = fitz.open(src) if isinstance(src, str) else fitz.open(stream=src, filetype="pdf")
    total = len(doc)
    limit = min(total, max_pages) if max_pages and max_pages < total else total
    if limit < total:
        logger.info("[OCR] PDF has %d pages; rendering only first %d (zoom=%.1f)", total, limit, zoom)
    mat = fitz.Matrix(zoom, zoom)
    images = []
    for page in list(doc)[:limit]:
        pix = page.get_pixmap(matrix=mat)
        images.append(Image.open(io.BytesIO(pix.tobytes("png"))))
    return images


def _run_paddleocr(images) -> tuple:
    """Run PaddleOCR out-of-process in the isolated `ocr-venv` (paddlepaddle/
    paddleocr are deliberately kept out of the main backend venv to avoid
    dependency conflicts), passing rendered page images as temp PNG files."""
    if not os.path.exists(OCR_VENV_PYTHON):
        raise RuntimeError(f"ocr-venv python not found at {OCR_VENV_PYTHON}")

    tmp_paths = []
    try:
        for img in images:
            f = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
            img.save(f.name, "PNG")
            f.close()
            tmp_paths.append(f.name)

        proc = subprocess.run(
            [OCR_VENV_PYTHON, PADDLE_WORKER, *tmp_paths],
            capture_output=True, text=True, timeout=600,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"paddle worker exited {proc.returncode}: {proc.stderr[-500:]}")
        result = json.loads(proc.stdout.strip().splitlines()[-1])
        return result["text"], result["confidence"]
    finally:
        for p in tmp_paths:
            try:
                os.unlink(p)
            except Exception:
                pass


import re as _re_ocr
_DET_TAG_RE = _re_ocr.compile(r"<\|det\|>.*?<\|/det\|>", _re_ocr.DOTALL)
_REF_TAG_RE = _re_ocr.compile(r"</?\|ref\|>")


def _html_table_to_plain_text(text):
    """Convert any <table>...</table> blocks in OCR output into simple
    readable lines (one per row, cells joined by ' | '), since raw HTML
    table markup confuses the downstream LLM into fabricating or skipping
    financial figures. Leaves non-table text untouched."""
    if "<table" not in text.lower():
        return text
    try:
        soup = bs4.BeautifulSoup(text, "html.parser")
        for table in soup.find_all("table"):
            lines = []
            for row in table.find_all("tr"):
                cells = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
                cells = [c for c in cells if c]
                if cells:
                    lines.append(" | ".join(cells))
            table.replace_with("\n".join(lines))
        return soup.get_text()
    except Exception as e:
        logger.warning("[OCR] HTML table cleanup failed, using raw text: %s", e)
        return text


def _clean_unlimited_ocr_output(raw):
    text = _DET_TAG_RE.sub("", raw)
    text = _REF_TAG_RE.sub("", text)
    text = _html_table_to_plain_text(text)
    return text.strip()


def _ocr_one_page(img, url=None, info=None):
    """OCR one page image. If `info` is a dict, it is filled with the page's
    finish_reason and completion token count (for per-page logging)."""
    buf = io.BytesIO()
    img.save(buf, "PNG")
    img_b64 = base64.b64encode(buf.getvalue()).decode()
    payload = {
        "model": llm_config.OCR_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": "<image>document parsing."},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64," + img_b64}},
        ]}],
        "max_tokens": _OCR_MAX_TOKENS,
        "temperature": 0.0,
        "skip_special_tokens": False,
        "vllm_xargs": {"ngram_size": 35, "window_size": 128},
    }
    url = url or UNLIMITED_OCR_URL
    t0 = time.monotonic()
    try:
        res = _requests.post(url, json=payload, timeout=180)
    except Exception as e:
        request_log.record("ocr", llm_config.OCR_MODEL, url, t0, status="error", error=e)
        raise
    request_log.record("ocr", llm_config.OCR_MODEL, url, t0, response=res,
                       error=None if res.ok else res.text[:300])
    res.raise_for_status()
    body = res.json()
    choice = body["choices"][0]
    if info is not None:
        info["finish"] = choice.get("finish_reason")
        info["tokens"] = (body.get("usage") or {}).get("completion_tokens")
    return _clean_unlimited_ocr_output(choice["message"]["content"])


def _endpoint_order(first: int) -> list:
    """All endpoints starting at `first` (round-robin), ones in cooldown moved
    to the end — still tried as a last resort rather than failing outright."""
    n = len(OCR_ENDPOINTS)
    order = [OCR_ENDPOINTS[(first + i) % n] for i in range(n)]
    now = time.monotonic()
    with _down_lock:
        up = [u for u in order if _down_until.get(u, 0) <= now]
    return up + [u for u in order if u not in up]


def _ocr_page_with_fallback(img, first: int, label: str = "") -> str:
    errors = []
    with _inflight:
        for url in _endpoint_order(first):
            info = {}
            t0 = time.perf_counter()
            try:
                text = _ocr_one_page(img, url, info)
                with _down_lock:
                    _down_until.pop(url, None)
                host = url.split("/")[2]
                logger.info("[OCR] %s -> %s chars=%d tokens=%s finish=%s %.1fs",
                            label, host, len(text), info.get("tokens"), info.get("finish"), time.perf_counter() - t0)
                if info.get("finish") == "length":
                    logger.warning("[OCR] %s hit the %d-token OCR output limit on %s — page text may be cut "
                                   "or a repetition loop", label, _OCR_MAX_TOKENS, host)
                return text
            except Exception as e:
                errors.append(f"{url}: {e}")
                if len(OCR_ENDPOINTS) > 1:
                    logger.warning("[OCR] %s endpoint %s failed (%s) — trying the next one", label, url, e)
                    with _down_lock:
                        _down_until[url] = time.monotonic() + llm_config.OCR_ENDPOINT_COOLDOWN
    if len(errors) == 1:
        raise RuntimeError(errors[0])
    raise RuntimeError("all OCR endpoints failed: " + " | ".join(errors))


def _run_unlimited_ocr(images, max_workers: int = None, name: str = ""):
    from concurrent.futures import ThreadPoolExecutor
    if not images:
        return "", 0.0
    n = len(OCR_ENDPOINTS)
    total = len(images)
    workers = min(total, (max_workers or llm_config.OCR_WORKERS_PER_ENDPOINT) * n)
    tag = (name + " ") if name else ""
    with ThreadPoolExecutor(max_workers=workers) as ex:
        page_texts = list(ex.map(request_log.carry(
            lambda ip: _ocr_page_with_fallback(ip[1], next(_rr_counter) % n, f"{tag}page {ip[0] + 1}/{total}")),
            enumerate(images)))
    text = "\n\n".join(page_texts).strip()
    confidence = 0.95 if text else 0.0
    return text, confidence, page_texts


def ocr_pdf(src, max_chars: int = 40000, max_pages: int = 40, name: str = "") -> dict:
    """Run the Unlimited-OCR -> PaddleOCR -> EasyOCR -> Tesseract fallback chain.

    `src` may be a file path (str) or raw PDF bytes.
    `max_pages` caps how many pages are OCR'd (default 40); for very large
    scanned PDFs this prevents OOM and multi-hour runtimes.
    Zoom is chosen adaptively: 4.0 for ≤10 pages (max accuracy), 2.0 for
    larger documents (still excellent for OCR, 4× less data per page).
    Returns {"text", "engine_used", "confidence", "processing_time", "pages",
    "n_pages"}: "pages" is the per-page text (unlimited-ocr only, NOT cut to
    max_chars; [] otherwise) and "n_pages" the PDF's total page count, so a
    caller can tell which pages were never OCR'd because of max_pages."""
    start = time.perf_counter()

    # Peek at page count to pick zoom before rendering
    try:
        import fitz as _fitz
        _peek = _fitz.open(stream=src, filetype="pdf") if isinstance(src, bytes) else _fitz.open(src)
        n_pages = len(_peek)
        _peek.close()
    except Exception:
        n_pages = 0

    zoom = 4.0 if n_pages <= 10 else 2.0

    try:
        images = _pdf_to_images(src, zoom=zoom, max_pages=max_pages)
    except Exception as e:
        logger.warning("[OCR] PDF->image conversion failed: %s", e)
        return {"text": "", "engine_used": None, "confidence": 0.0,
                "processing_time": time.perf_counter() - start}

    # 0) Unlimited-OCR -- new primary engine, tried first
    try:
        text, confidence, page_texts = _run_unlimited_ocr(images, name=name)
        logger.info("[OCR] unlimited-ocr%s: %d page(s) confidence=%.3f chars=%d%s", f" {name}" if name else "",
                    len(images), confidence, len(text),
                    f" (cut to max_chars={max_chars})" if len(text) > max_chars else "")
        if text.strip():
            return {"text": text[:max_chars], "engine_used": "unlimited-ocr", "confidence": confidence,
                    "processing_time": time.perf_counter() - start,
                    "pages": page_texts, "n_pages": n_pages or len(images)}
        logger.info("[OCR] unlimited-ocr produced no text -- falling back to paddleocr")
    except Exception as e:
        logger.warning("[OCR] unlimited-ocr failed: %s -- falling back to paddleocr", e)
    # 1) PaddleOCR — last resort, so its result is returned regardless of
    # confidence (below-threshold text is still reported, with its real
    # confidence value, rather than discarded as empty).
    try:
        text, confidence = _run_paddleocr(images)
        logger.info("[OCR] paddleocr: confidence=%.3f chars=%d", confidence, len(text))
        if confidence < CONFIDENCE_THRESHOLD:
            logger.info("[OCR] paddleocr below confidence threshold (%.3f < %.2f) — returning anyway, no further fallback",
                        confidence, CONFIDENCE_THRESHOLD)
        return {"text": text[:max_chars], "engine_used": "paddleocr" if text.strip() else None,
                "confidence": confidence, "processing_time": time.perf_counter() - start,
                "pages": [], "n_pages": n_pages or len(images)}
    except Exception as e:
        logger.warning("[OCR] paddleocr failed: %s", e)

    return {"text": "", "engine_used": None, "confidence": 0.0,
            "processing_time": time.perf_counter() - start}


# ── PAN validation ────────────────────────────────────────────────────────────
# Indian PAN format: AAAAA9999A — 5 letters, 4 digits, 1 letter.

PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]$")
PAN_CANDIDATE_REGEX = re.compile(r"\b[A-Za-z0-9]{10}\b")

_DIGIT_TO_LETTER = {"0": "O", "5": "S", "1": "I"}
_LETTER_TO_DIGIT = {"O": "0", "S": "5", "I": "1"}


def _fix_pan_candidate(candidate: str) -> str:
    """OCR commonly confuses 0<->O, 5<->S, 1<->I. A PAN's positions 0-4 and 9
    must be letters and positions 5-8 must be digits — swap any of those three
    confusable characters into the class the position expects."""
    chars = list(candidate)
    for i, ch in enumerate(chars):
        expect_letter = i < 5 or i == 9
        if expect_letter and ch in _DIGIT_TO_LETTER:
            chars[i] = _DIGIT_TO_LETTER[ch]
        elif not expect_letter and ch in _LETTER_TO_DIGIT:
            chars[i] = _LETTER_TO_DIGIT[ch]
    return "".join(chars)


def validate_pan(candidate: str, confidence: float = None) -> dict:
    """Validate/correct a PAN-like OCR token against the AAAAA9999A format.

    Tries the raw token first; if it doesn't match, swaps commonly-confused
    OCR characters (0<->O, 5<->S, 1<->I) into the position the format expects
    and re-checks. `confidence` is the OCR engine's confidence for this text
    (e.g. from ocr_pdf()'s "confidence" field) — when given and below
    CONFIDENCE_THRESHOLD, or when no valid format could be found at all, the
    result is flagged needs_review=True for manual review.

    Returns {"input", "pan", "valid", "corrected", "needs_review"}."""
    raw = (candidate or "").strip().upper()
    low_confidence = confidence is not None and confidence < CONFIDENCE_THRESHOLD

    if PAN_REGEX.match(raw):
        return {"input": raw, "pan": raw, "valid": True, "corrected": False,
                "needs_review": low_confidence}

    if len(raw) == 10:
        fixed = _fix_pan_candidate(raw)
        if PAN_REGEX.match(fixed):
            return {"input": raw, "pan": fixed, "valid": True, "corrected": True,
                    "needs_review": low_confidence}

    return {"input": raw, "pan": None, "valid": False, "corrected": False, "needs_review": True}


def find_pans(text: str, confidence: float = None) -> list:
    """Scan an OCR'd text blob for PAN-shaped 10-character tokens and validate
    each with validate_pan(). Candidates need at least 2 letters and 2 digits
    already present (before correction) to be considered PAN-shaped at all —
    this filters out pure-digit account/phone numbers and plain words that
    would otherwise slip through the 0/O/5/S/1/I substitution."""
    seen, results = set(), []
    for m in PAN_CANDIDATE_REGEX.finditer(text or ""):
        token = m.group(0).upper()
        if token in seen:
            continue
        seen.add(token)
        n_alpha = sum(1 for c in token if c.isalpha())
        n_digit = sum(1 for c in token if c.isdigit())
        if n_alpha < 2 or n_digit < 2:
            continue
        results.append(validate_pan(token, confidence))
    return results
