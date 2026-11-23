"""Conversation history store — Redis-backed, last N turns per session."""
from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger("apex")

_MAX_TURNS = 10
_VERBATIM_TAIL = 4
_TTL_SECONDS = 8 * 3600   # a work day — 1h dropped the chat over lunch


class ConversationStore:
    """Stores and retrieves conversation turns keyed by session token."""

    def __init__(self, redis_client, max_turns: int = _MAX_TURNS):
        self._redis = redis_client
        self._max_turns = max_turns

    # ── internal ───────────────────────────────────────────────────────────

    def _key(self, session_token: str, use_case: str = "general") -> str:
        return f"conv:{session_token}:{use_case or 'general'}"

    def _load(self, session_token: str, use_case: str = "general") -> list[dict]:
        try:
            raw = self._redis.get(self._key(session_token, use_case))
            if raw:
                return json.loads(raw)
        except Exception as exc:
            logger.warning("[ConvStore] load error: %s", exc)
        return []

    def _save(self, session_token: str, turns: list[dict], use_case: str = "general") -> None:
        try:
            self._redis.set(
                self._key(session_token, use_case),
                json.dumps(turns, ensure_ascii=False),
                ex=_TTL_SECONDS,
            )
        except Exception as exc:
            logger.warning("[ConvStore] save error: %s", exc)

    # ── public API ─────────────────────────────────────────────────────────

    def add_turn(self, session_token: str, user_input: str, assistant_reply: str, use_case: str = "general") -> None:
        """Append a turn; compress overflow into a rolling summary slot.

        Turns are stored per (session_token, use_case) so switching modes
        (e.g. sap -> general) never leaks the other mode's history into the prompt.
        """
        turns = self._load(session_token, use_case)
        turns.append({
            "ts": int(time.time()),
            "user": user_input[:500],
            "assistant": assistant_reply[:3000],   # 800 lost most of an extraction answer
            "use_case": use_case,
        })
        if len(turns) > self._max_turns:
            to_compress = turns[: len(turns) - self._max_turns + 1]
            rest = turns[len(turns) - self._max_turns + 1 :]
            summary_lines = [
                "Q: " + t["user"][:80] + " -> A: " + t["assistant"][:120]
                for t in to_compress
                if not t.get("_summary")
            ]
            summary_entry = {
                "ts": to_compress[0]["ts"],
                "_summary": True,
                "user": "[Earlier context]",
                "assistant": " | ".join(summary_lines),
            }
            turns = [summary_entry] + rest
        self._save(session_token, turns, use_case)

    def get_history(self, session_token: str, use_case: str = "general") -> list[dict]:
        """Return up to max_turns previous turns for this mode (oldest first)."""
        return self._load(session_token, use_case)

    def format_for_prompt(self, session_token: str, use_case: str = "general") -> str:
        """Return this mode's history for LLM injection.

        Older turns (beyond the verbatim tail) are compressed into compact
        one-liners so the prompt stays concise while retaining context.
        """
        turns = self._load(session_token, use_case)
        if not turns:
            return ""
        verbatim = turns[-_VERBATIM_TAIL:]
        older = turns[: len(turns) - len(verbatim)]
        lines = []
        if older:
            compact = " | ".join(
                t["assistant"]
                if t.get("_summary")
                else "Q: " + t["user"][:80] + " -> A: " + t["assistant"][:120]
                for t in older
            )
            lines.append("[Earlier] " + compact)
        for t in verbatim:
            if t.get("_summary"):
                lines.append("[Earlier context] " + t["assistant"])
            else:
                lines.append("User: " + t["user"])
                lines.append("Apex: " + t["assistant"])
        return "\n".join(lines)

    def clear(self, session_token: str, use_case: str = "general") -> None:
        try:
            self._redis.delete(self._key(session_token, use_case))
            self._redis.delete(self._file_key(session_token, use_case))
        except Exception as exc:
            logger.warning("[ConvStore] clear error: %s", exc)

    # ── last-uploaded-file memory ─────────────────────────────────────────
    # A file attached once should stay "in scope" for follow-up questions in
    # the same conversation, the way Claude/ChatGPT keep an uploaded file
    # available without re-uploading it every message — otherwise a plain
    # follow-up (no file re-attached) has nothing but a short history summary
    # to go on and the model ends up guessing/hallucinating specifics.

    def _file_key(self, session_token: str, use_case: str = "general") -> str:
        # Intentionally NOT use_case-scoped. The upload turn and a later
        # plain-text follow-up (e.g. "save this as excel") can carry
        # different use_case values from the frontend -- a per-use_case key
        # silently lost the file on that follow-up. One last-uploaded-file
        # per session is what every caller actually wants.
        return f"lastfile:{session_token}"

    def set_last_file(self, session_token: str, filename: str, content: str, use_case: str = "general") -> None:
        try:
            self._redis.set(
                self._file_key(session_token, use_case),
                # whole OCR'd statement (40k cut a 35-page PDF); llm_client trims to the context
                json.dumps({"filename": filename, "content": content[:100000]}, ensure_ascii=False),
                ex=_TTL_SECONDS,
            )
        except Exception as exc:
            logger.warning("[ConvStore] set_last_file error: %s", exc)

    def get_last_file(self, session_token: str, use_case: str = "general") -> dict | None:
        try:
            raw = self._redis.get(self._file_key(session_token, use_case))
            if raw:
                return json.loads(raw)
        except Exception as exc:
            logger.warning("[ConvStore] get_last_file error: %s", exc)
        return None
