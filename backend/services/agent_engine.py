"""Shared agent engine: the model plans, calls tools, sees the results, repeats.

    for event in agent_engine.run(agent, email, prompt, trigger="chat"):
        event = {"type": "step",   "label": "Looking up stock..."}       progress
              | {"type": "tool",   "name", "ok", "ms"}                    one tool call finished
              | {"type": "answer", "text", "status", "run_id", "unverified": [..]}   last event

Used by the chat (blueprints/assistant.py, agents whose config has engine tools)
and by the background runner (services/agent_runner.py).

- At most MAX_STEPS model calls; after that the model must answer with what it has.
- Every tool call is logged in agent_store (arguments, result, time, error).
- Only tools listed in the agent's config, and only kinds in agent_tools.ALLOWED_KINDS.
- Numbers: tools compute them; the final answer is checked and any figure that is
  in neither a tool result nor the user's message is listed under the answer.
"""
from __future__ import annotations

import json
import logging
import re
import time

from services import agent_store, agent_tools, llm_client

logger = logging.getLogger("apex.agent_engine")

MAX_STEPS = 8
_RESULT_CHARS = 12000          # what one tool result may add to the conversation

ENGINE_RULES = """

How you work:
- You have tools. Call them to get facts; never answer a data question from memory.
- Every number you write must come from a tool result (or the user's message). Never
  estimate, round differently, invent or recall a figure. If a sum, difference, percentage
  or average is needed and no tool gave it, call `calculate` (if you have it) or say you can't.
- If a tool returns an error, read it: fix the arguments and retry once, or tell the user
  plainly what is missing (e.g. which brand they meant). Do not guess.
- Sending anything (email, ticket) is never done by you: proposing it puts it in the
  Approvals list, and a person decides. Say so.
- When you have what you need, answer concisely, with a table for lists of figures.
"""

# An answer that says an email/ticket was prepared or sent when no propose tool
# succeeded in this run is false — the model is sent back once to fix it.
_CLAIM_RE = re.compile(
    r"\b(e-?mail|mail|ticket|draft)\b[^.\n]{0,80}\b(prepared|drafted|created|sent|saved|queued|"
    r"waiting for (?:your )?approval|pending approval|awaiting approval)\b"
    r"|\b(waiting|pending|awaiting) (?:for )?(?:your )?approval\b", re.IGNORECASE)
_CLAIM_NOTE = ("Your answer says something was prepared, drafted or sent, but no propose tool succeeded in "
               "this conversation, so nothing exists. Either call the propose tool now with the exact "
               "figures from the tool results, or rewrite your answer without claiming it.")


# qwen3-coder sometimes leaves a half-written tool call in its text (the parser
# only lifts complete ones); never show that markup to the user.
# ── require_tool guard (agent option require_tool: true) ─────────────────────
# The model sometimes answers a real question WITHOUT calling any tool and invents the content (an SOP
# answer with a made-up "Source:", a stock table). For such agents: no tool -> sent back once with
# _NO_TOOL_NOTE and tool_choice="required" (vLLM must then call a tool); still no data tool ->
# NO_TOOL_ANSWER, never the model's text. Helper tools (dates, maths) alone do not count as a check.
# Small talk (decided by code from the user's own message) is the only thing answered without a tool.
_HELPER_TOOLS = {"resolve_period", "calculate"}
NO_TOOL_ANSWER = "I could not check this properly. Please ask again."
_NO_TOOL_NOTE = ("Use your tools: you answered without calling any tool. Call the right tool for the user's "
                 "question now and answer only from its result.")
_SMALL_TALK_RE = re.compile(
    r"^\W*(?:hi+|hello+|hey+|hii+|namaste|namaskar|good\s+(?:morning|afternoon|evening|night)|"
    r"thanks?(?:\s+(?:a\s+lot|so\s+much|you(?:\s+(?:so|very)\s+much)?))?|thank\s+you(?:\s+(?:so|very)\s+much)?|thx|ty|"
    r"dhanyavaad|dhanyavad|shukriya|ok(?:ay)?|ok\s+thanks?|great|cool|nice|perfect|bye|good\s*bye|see\s+you|"
    r"what\s+can\s+you\s+do|what\s+do\s+you\s+do|who\s+are\s+you|what\s+are\s+you|how\s+can\s+you\s+help(?:\s+me)?|"
    r"how\s+do\s+(?:i|you)\s+use\s+(?:you|this)|help)"
    r"(?:[\s,!.]+(?:there|team|sir|ji|bhai|apex|agent|again))*\W*$", re.IGNORECASE)


# general_chat (agent option): a general / conceptual question is answered from the model's own
# knowledge with NO tools (no recon run, no earlier results repeated). Decided by code from the user's
# own message, never by the model: no digits (dates, SKUs, amounts) and no request to fetch / run / send
# something, AND either a question form ("kya hai", "what is", "difference", "samjhao" ...) or none of
# the agent's data words. Everything else stays under require_tool.
_ACTION_RE = re.compile(
    r"\b(?:run|re-?run|chala\w*|chalao|give|de\s*do|dedo|do\s+na|show|dikha\w*|check|verify|list|nikal\w*|"
    r"bhej\w*|send|mail\s+kar\w*|draft|approve|reject|pending|download|report\s+do|start|karo\s+recon|"
    r"recon\s+karo|status|kitna|kitne|kitni|how\s+many|how\s+much|which|kaun\s*s[ae]|kon\s*s[ae])\b", re.IGNORECASE)
_QUESTION_RE = re.compile(
    r"\b(?:kya\s+(?:hai|hota|hoti|hote|matlab)|kise\s+kehte|matlab|meaning|what\s+(?:is|are|does|do)|"
    r"why|kyu|kyon|kyun|how\s+(?:does|do|is|to)|kaise\s+(?:kaam|hota|karte|kare|likh)|difference|farak|fark|"
    r"antar|explain|samjha\w*|define|definition|example|likhna|likh\s+do|help\s+me\s+write)\b",
    re.IGNORECASE)


def _has_word(low, words):
    return any(re.search(r"\b" + re.escape(w) + r"\b", low) for w in words)


def is_general_question(text, data_words=(), result_words=()):
    """A general / conceptual question that needs no data lookup (see general_chat above).
    result_words (e.g. gaps, delta, approvals): asking about them is always a data request."""
    t = (text or "").strip()
    if not t or len(t) > 400 or re.search(r"\d", t) or _ACTION_RE.search(t):
        return False
    low = t.lower()
    if _has_word(low, result_words):
        return False
    if _QUESTION_RE.search(t):
        return True
    return not _has_word(low, data_words)


_GENERAL_NOTE = ("\nThis message is a GENERAL question, not a request for data: answer it briefly from your own "
                 "knowledge, in the user's language. Do not run or repeat any reconciliation and do not quote "
                 "figures from earlier results. If the user really wants data, tell them what to ask "
                 "(e.g. 'run HP ASPEN recon', 'Asus recon September 2026').")


def is_small_talk(text):
    """Greeting / thanks / "what can you do" - the user's whole message, no numbers."""
    text = (text or "").strip()
    return len(text) <= 60 and not re.search(r"\d", text) and bool(_SMALL_TALK_RE.match(text))


# "Check that document again" -> a fresh document_check, decided by code: the model tended to repeat the
# earlier result from the chat history and only called the tool after the nudge. Only explicit document
# words count ("check it again" after a stock answer is left to the model + the require_tool guard).
_RECHECK_RE = re.compile(r"\b(?:re-?check|check|verify|run|do)\b.{0,40}?\b(?:again|once\s+more|one\s+more\s+time|"
                         r"dobara|phir\s+se|fir\s+se)\b|\bre-?check\b|\b(?:dobara|phir\s+se|fir\s+se)\b.{0,40}?\bcheck\b",
                         re.IGNORECASE)
_DOC_WORD_RE = re.compile(r"\b(?:documents?|docs?|invoices?|challans?|pdfs?|files?|uploads?|bills?)\b", re.IGNORECASE)


def is_doc_recheck(text):
    text = text or ""
    return bool(_RECHECK_RE.search(text) and _DOC_WORD_RE.search(text))


_TOOL_MARKUP_RE = re.compile(r"<tool_call>.*?(</tool_call>|$)|</?tool_call>|<function=[^>]*>.*?(</function>|$)",
                             re.DOTALL)


def _clean(text):
    return _TOOL_MARKUP_RE.sub("", text or "").strip()


def _warnings(results):
    """Top-level "warning" values from tool results (e.g. TEST DATA)."""
    out = []
    for text in results:
        try:
            w = json.loads(text).get("warning")
        except Exception:
            continue
        if w and w not in out:
            out.append(str(w))
    return out


def _cited_sources(results):
    """Top-level "sources" lists from tool results (e.g. SOP passages: "file — section")."""
    out = []
    for text in results:
        try:
            src = json.loads(text).get("sources") or []
        except Exception:
            continue
        for s in src if isinstance(src, list) else []:
            if s and s not in out:
                out.append(str(s))
    return out


# "PGI (Post Goods Issue)" — an expansion in brackets right after an abbreviation
_EXPANSION_RE = re.compile(r"\b([A-Z][A-Z0-9]{1,6})\s*\(([A-Z][A-Za-z]+(?:[\s-]+[A-Za-z]+){0,6})\)")


def _strip_invented_expansions(results, answer):
    """When a tool result asks for its exact terms ("strict_terms": true), remove bracketed
    expansions of abbreviations that appear in none of the results (the model's own guess)."""
    strict, corpus = False, []
    for text in results:
        corpus.append(text.lower())
        try:
            strict = strict or bool(json.loads(text).get("strict_terms"))
        except Exception:
            pass
    if not strict:
        return answer, []
    blob, removed = "\n".join(corpus), []

    def fix(m):
        if m.group(2).lower() in blob:
            return m.group(0)
        removed.append(m.group(0))
        return m.group(1)
    return _EXPANSION_RE.sub(fix, answer), removed


def _source_notes(results, answer):
    """Notes that must accompany a cited document (tool result "source_notes": {file: note}),
    e.g. "the SOP covers the Central warehouse only" — added when the answer cites that file
    but does not carry the note itself."""
    out, low = [], answer.lower()
    for text in results:
        try:
            notes = json.loads(text).get("source_notes") or {}
        except Exception:
            continue
        for fname, note in (notes.items() if isinstance(notes, dict) else []):
            key = str(note).lower()[:30]
            if fname.lower() in low and key not in low and not any(n.lower()[:30] == key for n in out):
                out.append(str(note))
    return out


def _unchecked_refusal(agent, answer, called):
    """A tool whose refusal phrase ("Not covered ...") is in the answer but which never ran."""
    low = answer.lower()
    for name in agent["tools"]:
        t = agent_tools.get(name)
        phrase = t and t.get("refusal_phrase")
        if phrase and phrase.lower()[:20] in low and name not in called:
            return name, phrase
    return None


_LIMIT_NOTE = ("You have used all your tool steps. Answer now using only the tool results above; "
               "say clearly what you could not finish.")


def _label(name, args):
    t = agent_tools.get(name)
    hint = ", ".join(f"{k}={v}" for k, v in list(args.items())[:3] if isinstance(v, (str, int, float)))
    return f"Using {name}" + (f" ({hint[:80]})" if hint else "") + "…" if t else f"Unknown tool {name}"


# The user named a relative period -> dates must come from resolve_period (server clock), not
# from the model's training data (it fetched 2024 data for "today").
_RELATIVE_RE = re.compile(
    r"\b(today|yesterday|aaj|kal|parso|mtd|qtd|ytd|month to date|q[1-4]|last\s+\d+\s+days?|"
    r"(this|last|previous|current|pichle)\s+(week|month|mahine|quarter|year|fy|financial year))\b", re.IGNORECASE)
_DATE_ARG_RE = re.compile(r"date|as_of|period|year|month|day|start|end|^from$|_from$|^from_", re.IGNORECASE)


def _period_guard(name, args, ctx):
    if name in ("resolve_period", "calculate"):
        return
    said = _RELATIVE_RE.search(ctx.get("prompt") or "")
    if not said:
        return
    years = {y for k, v in args.items() if _DATE_ARG_RE.search(str(k)) for y in re.findall(r"20\d{2}", str(v))}
    if not years:
        return
    resolved = ctx.get("resolved_periods") or []
    if not resolved:
        raise agent_tools.ToolError(
            f'The user said "{said.group(0)}". Call resolve_period with those words first and use '
            "the exact dates it returns.")
    allowed = {str(y) for r in resolved for y in range(int(r["from"][:4]), int(r["to"][:4]) + 1)}
    bad = sorted(years - allowed)
    if bad:
        periods = "; ".join(f"{r['label']}: {r['from_ddmmyyyy']} - {r['to_ddmmyyyy']}" for r in resolved)
        raise agent_tools.ToolError(f"{', '.join(bad)} is not in the period resolve_period returned "
                                    f"({periods}). Use those dates.")


def _run_tool(call, agent, ctx, step, sources):
    """Execute one tool call; always returns the text the model will see."""
    fn = call.get("function") or {}
    name = fn.get("name") or ""
    raw_args = fn.get("arguments") or "{}"
    t0 = time.time()
    ok, result, error = False, None, None
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
        if not isinstance(args, dict):
            raise agent_tools.ToolError("arguments must be a JSON object")
        t = agent_tools.get(name)
        if t is None or name not in agent["tools"]:
            raise agent_tools.ToolError(f"tool '{name}' is not available to this agent")
        if t["kind"] not in agent_tools.ALLOWED_KINDS:
            raise agent_tools.ToolError(f"tool '{name}' changes data and is not enabled")
        _period_guard(name, args, ctx)
        if t["kind"] == "propose":
            # what goes out to people must only carry figures the system produced —
            # the model may call this in the same step as `calculate`, before it has
            # seen the result, so check against what was known BEFORE this step
            bad = unverified_numbers(json.dumps(args, ensure_ascii=False), sources)
            if bad:
                raise agent_tools.ToolError(
                    f"these figures are not from any tool result yet: {', '.join(bad[:8])}. "
                    "If a tool call in this same step produces them, read its result and propose again; "
                    "otherwise get them from a tool first (e.g. calculate).")
        out = t["fn"](args, ctx)
        result = out if isinstance(out, str) else json.dumps(out, default=str, ensure_ascii=False)
        ok = True
    except json.JSONDecodeError:
        error = "arguments were not valid JSON"
    except agent_tools.ToolError as exc:
        error = str(exc)
    except Exception as exc:                       # tool bug / upstream API down
        logger.exception("[Agent] tool %s failed", name)
        error = f"the tool failed: {type(exc).__name__}"
    ms = int((time.time() - t0) * 1000)
    shown = result if ok else json.dumps({"error": error})
    if len(shown) > _RESULT_CHARS:
        shown = shown[:_RESULT_CHARS] + ' …[result cut; ask for a narrower query]'
    agent_store.log_tool_call(ctx["run_id"], step, agent["id"], ctx["email"], name or "?", str(raw_args)[:4000],
                              ok, result=shown, error=error, ms=ms)
    logger.info("[Agent] run=%s step=%d tool=%s ok=%s %dms", ctx["run_id"][:8], step, name, ok, ms)
    return name, ok, ms, shown


_EMAIL_IN_TEXT_RE = re.compile(r"[A-Za-z0-9._%+'\-]+@[A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+")


# ── number check ─────────────────────────────────────────────────────────────
_NUM_RE = re.compile(r"(?<![\w.])-?\d[\d,]*(?:\.\d+)?")
# "-Rs 143.44" / "-₹143.44" in a tool result is the negative amount -143.44 (the currency mark sits
# between the sign and the digits, so _NUM_RE alone only sees 143.44 and the model's "-143.44" got flagged)
_NEG_MONEY_RE = re.compile(r"(?<![\w.])[-−]\s*(?:Rs\.?|INR|₹)\s*(\d[\d,]*(?:\.\d+)?)")


def _numbers(text):
    out = set()
    for m in _NUM_RE.findall(text or ""):
        try:
            out.add(round(float(m.replace(",", "")), 2))
        except ValueError:
            pass
    for m in _NEG_MONEY_RE.findall(text or ""):
        try:
            out.add(-round(float(m.replace(",", "")), 2))
        except ValueError:
            pass
    return out


def unverified_numbers(answer, sources):
    """Figures in the answer that appear in no tool result / user message.
    Small integers (list numbering, counts like '3 branches') are ignored."""
    known = set()
    for s in sources:
        known |= _numbers(s)
    found = []
    for m in _NUM_RE.findall(answer or ""):
        try:
            v = round(float(m.replace(",", "")), 2)
        except ValueError:
            continue
        if abs(v) <= 12 and v == int(v):
            continue
        if v not in known and m not in found:
            found.append(m)
    return found


# ── date check: a date in the answer must be in a tool result or the user's message ─
_MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                         "nov", "dec"], 1)}
_DATE_RES = [
    (re.compile(r"(?<!\d)(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?!\d)"), "ymd"),        # also 2026-10-21T23:59
    (re.compile(r"(?<!\d)(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})(?!\d)"), "dmy"),               # Indian style 15-10-2026
    (re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?\s+([A-Za-z]{3})[a-z]*\.?,?\s+(\d{4})\b"), "d_mon_y"),
    (re.compile(r"\b([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\b"), "mon_d_y"),
]


def _dates(text):
    """All calendar dates in the text, as (y, m, d), whatever the format."""
    out = []
    for rx, kind in _DATE_RES:
        for g in rx.findall(text or ""):
            try:
                if kind == "ymd":
                    y, m, d = int(g[0]), int(g[1]), int(g[2])
                elif kind == "dmy":
                    d, m, y = int(g[0]), int(g[1]), int(g[2])
                elif kind == "d_mon_y":
                    d, m, y = int(g[0]), _MONTHS[g[1].lower()], int(g[2])
                else:
                    m, d, y = _MONTHS[g[0].lower()], int(g[1]), int(g[2])
            except (KeyError, ValueError):
                continue
            if 1 <= m <= 12 and 1 <= d <= 31:
                out.append(((y, m, d), "-".join(map(str, g))))
    return out


def unverified_dates(answer, sources):
    """Dates in the answer that appear in no tool result / user message (any format)."""
    known = {ymd for s in sources for ymd, _ in _dates(s)}
    return list(dict.fromkeys(f"{y:04d}-{m:02d}-{d:02d}" for (y, m, d), _ in _dates(answer) if (y, m, d) not in known))


def fixed_reply(agent, text):
    """agents_config fixed_replies: a canned answer decided by code (no model, no tool), e.g. the BOS Agent's
    "vendor statement recon is not available yet" - the model kept running other tools for these."""
    low = (text or "").strip().lower()
    for r in agent.get("fixed_replies") or ():
        try:
            if re.search(r["match"], low) and not (r.get("unless") and re.search(r["unless"], low)):
                return str(r["reply"]).strip()
        except re.error:
            logger.warning("[Agent] bad fixed_replies regex in %s: %r", agent.get("id"), r.get("match"))
    return None


# ── the loop ─────────────────────────────────────────────────────────────────
def run(agent, email, prompt, *, trigger="chat", history=None, extra_system=None, context=None):
    """Generator of progress events, ending with one {"type": "answer"} event.
    context: values set by code for the tools (e.g. {"uploaded_docs": [...]}) - the model never sees or types them."""
    run_id = agent_store.start_run(agent["id"], email, trigger, prompt)
    ctx = {**(context or {}), "run_id": run_id, "email": email, "agent_id": agent["id"], "trigger": trigger,
           "prompt": prompt}
    canned = fixed_reply(agent, prompt) if trigger == "chat" else None
    if canned:
        logger.info("[Agent] run=%s fixed reply (agents_config fixed_replies)", run_id[:8])
        agent_store.finish_run(run_id, "done", 0, answer=canned)
        yield {"type": "answer", "text": canned, "status": "done", "run_id": run_id, "unverified": []}
        return
    specs = agent_tools.specs_for(agent["tools"])
    system = agent["system_prompt"] + ENGINE_RULES + (("\n" + extra_system) if extra_system else "")
    messages = [{"role": "system", "content": system}]
    if history:
        messages.append({"role": "system", "content": f"Conversation so far:\n{history}"})
    messages.append({"role": "user", "content": prompt})
    sources = [prompt]
    step, status, answer = 0, "done", ""
    proposed, claim_checked = False, False
    blocked = []                               # hard-rule refusals the user must be told about
    called, refusal_checked = set(), False     # tools that ran; "not covered" re-check done
    gc = agent.get("general_chat")
    general = bool(agent.get("require_tool") and gc is not None and not is_small_talk(prompt)
                   and is_general_question(prompt, gc.get("data_words") or (), gc.get("result_words") or ()))
    if general:
        messages[0]["content"] += _GENERAL_NOTE
        logger.info("[Agent] run=%s general question - answered without tools", run_id[:8])
    need_tool = agent.get("require_tool") and not is_small_talk(prompt) and not general
    tool_nudged, force_tool = False, False     # require_tool: already sent back once / next step must call a tool
    must_call = "document_check" if "document_check" in agent["tools"] and is_doc_recheck(prompt) else None
    try:
        while True:
            step += 1
            limit_hit = step > MAX_STEPS
            if limit_hit:
                messages.append({"role": "user", "content": _LIMIT_NOTE})
            yield {"type": "step", "label": "Thinking…" if step == 1 else "Reading the results…"}
            if limit_hit or not specs or general:
                choice = "none"
            elif must_call and must_call not in called:
                choice = {"type": "function", "function": {"name": must_call}}
            else:
                choice = "required" if force_tool else "auto"
            reply = llm_client.chat_tools(agent["model"], messages, specs, tool_choice=choice,
                                          options={"temperature": 0.1, "num_predict": 2048})
            force_tool = False
            calls = reply["tool_calls"] if not limit_hit else []
            if not calls:
                answer = _clean(reply["content"])
                status = "step_limit" if limit_hit else "done"
                if need_tool and not (called - _HELPER_TOOLS):
                    if not tool_nudged and not limit_hit:
                        tool_nudged, force_tool = True, True
                        logger.warning("[Agent] run=%s answered without any tool — sending it back once", run_id[:8])
                        messages.append({"role": "assistant", "content": answer})
                        messages.append({"role": "user", "content": _NO_TOOL_NOTE})
                        continue
                    logger.warning("[Agent] run=%s still no tool after the nudge — answer withheld: %r",
                                   run_id[:8], answer[:200])
                    answer, status = NO_TOOL_ANSWER, "no_tool"
                    break
                unchecked = None if (limit_hit or refusal_checked) else _unchecked_refusal(agent, answer, called)
                if unchecked:
                    refusal_checked = True
                    logger.warning("[Agent] run=%s said '%s' without calling %s — asking again",
                                   run_id[:8], unchecked[1][:30], unchecked[0])
                    messages.append({"role": "assistant", "content": answer})
                    messages.append({"role": "user", "content":
                                     f"You answered \"{unchecked[1]}\" without calling {unchecked[0]}. Call "
                                     f"{unchecked[0]} now for the user's question and answer from its result."})
                    continue
                if not proposed and not claim_checked and not limit_hit and _CLAIM_RE.search(answer):
                    claim_checked = True
                    logger.warning("[Agent] run=%s claimed an action without proposing it — asking again", run_id[:8])
                    messages.append({"role": "assistant", "content": answer})
                    messages.append({"role": "user", "content": _CLAIM_NOTE})
                    continue
                break
            messages.append({"role": "assistant", "content": reply["content"] or "", "tool_calls": calls})
            known = list(sources)                   # figures known before this step's calls
            for call in calls:
                fn = call.get("function") or {}
                try:
                    preview = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    preview = {}
                yield {"type": "step", "label": _label(fn.get("name", ""), preview if isinstance(preview, dict) else {})}
                name, ok, ms, shown = _run_tool(call, agent, ctx, step, known)
                called.add(name)
                sources.append(shown)
                t = agent_tools.get(name)
                if ok and t and t["kind"] == "propose":
                    proposed = True
                if not ok and t and t["kind"] == "propose" and '"error": "blocked:' in shown:
                    blocked.append(json.loads(shown)["error"].split(". Tell the user")[0])
                messages.append({"role": "tool", "tool_call_id": call.get("id") or name, "name": name,
                                 "content": shown})
                yield {"type": "tool", "name": name, "ok": ok, "ms": ms}
    except Exception as exc:
        logger.exception("[Agent] run %s failed", run_id)
        agent_store.finish_run(run_id, "error", step, error=str(exc)[:1000])
        yield {"type": "answer", "status": "error", "run_id": run_id, "unverified": [],
               "text": "Sorry — the agent hit an error and stopped. Nothing was sent or changed. "
                       "Please try again; if it keeps happening, tell an admin (run " + run_id[:8] + ")."}
        return
    if not proposed and _CLAIM_RE.search(answer):
        answer += "\n\n> ⚠ No email or ticket was actually prepared in this run — nothing is waiting in Approvals."
    missing = [w for w in _warnings(sources) if w.lower()[:20] not in answer.lower()]
    if missing:
        answer = "\n".join(f"> ⚠ {w}" for w in missing) + "\n\n" + answer
    answer, removed = _strip_invented_expansions(sources, answer)
    if removed:
        logger.warning("[Agent] run=%s removed expansions not in the documents: %s", run_id[:8], removed[:10])
    if blocked and "blocked" not in answer.lower():
        answer += "\n\n> ⛔ Not prepared: " + "; ".join(dict.fromkeys(blocked))
    # outside addresses the user named: say so even if the model just left them out
    from services import agent_policy
    outside = [a for a in agent_policy.blocked_recipients(_EMAIL_IN_TEXT_RE.findall(prompt))
               if a.lower() not in answer.lower() or "can't send" not in answer.lower() and "cannot send" not in answer.lower()]
    if outside:
        answer += ("\n\n> ⛔ Nothing goes to " + ", ".join(dict.fromkeys(outside))
                   + ": company data may only be sent to @rptechindia.com addresses.")
    cited = _cited_sources(sources)
    if cited and not any(s.split(" — ")[0].lower() in answer.lower() for s in cited) \
            and "not covered" not in answer.lower():
        # the model answered from looked-up passages but named no source: list what it was given
        answer += "\n\nSources looked up: " + "; ".join(cited[:6])
    for note in _source_notes(sources, answer):
        answer = f"> ℹ {note}\n\n" + answer
    # a tool result with "answer_note" (e.g. "same numbers as the run at 14:40 - reused") is shown above the answer
    for text in sources[1:]:
        try:
            note = (json.loads(text) or {}).get("answer_note")
        except Exception:
            continue
        if isinstance(note, str) and note.strip() and note.strip() not in answer:
            answer = f"> ℹ {note.strip()}\n\n" + answer
    # a tool result with "answer_prefix" (e.g. the BOS BETA label) must open the answer - added by code
    for text in sources[1:]:
        try:
            pre = (json.loads(text) or {}).get("answer_prefix")
        except Exception:
            continue
        if isinstance(pre, str) and pre.strip() and not answer.lstrip().lstrip("*>⚠ ").startswith(pre.strip()):
            answer = f"**⚠ {pre.strip()}**\n\n" + answer.replace(pre.strip(), "").lstrip(" -:.\n")
    unverified = [] if general else unverified_numbers(answer, sources)   # general: no data was claimed
    if unverified:
        logger.warning("[Agent] run=%s figures not from tools: %s", run_id[:8], unverified[:10])
        answer += ("\n\n> ⚠ Check before using: " + ", ".join(unverified[:10])
                   + " did not come from a data lookup.")
    # a tool that writes the whole answer in code ("verbatim_reply": true) is shown exactly as written,
    # even if the model re-worded or shortened it (it dropped the page/line sources once)
    verbatim = []
    for text in sources[1:]:
        try:
            res = json.loads(text)
        except Exception:
            continue
        if isinstance(res, dict) and res.get("verbatim_reply") and res.get("reply") and res["reply"] not in verbatim:
            verbatim.append(res["reply"])
    if verbatim and not all(v in answer for v in verbatim):
        logger.warning("[Agent] run=%s model changed a verbatim tool reply - showing the tool's text", run_id[:8])
        answer = "\n\n".join(verbatim)
    bad_dates = [] if general else unverified_dates(answer, sources)
    if bad_dates:
        logger.warning("[Agent] run=%s dates not from tools: %s", run_id[:8], bad_dates[:10])
        answer += ("\n\n> ⚠ Check before using: date(s) " + ", ".join(bad_dates[:10])
                   + " did not come from a data lookup.")
        unverified = unverified + bad_dates
    agent_store.finish_run(run_id, status, step, answer=answer)
    yield {"type": "answer", "text": answer, "status": status, "run_id": run_id, "unverified": unverified}


def run_to_end(agent, email, prompt, **kw):
    """Non-streaming helper (background jobs): returns the final answer event."""
    last = None
    for ev in run(agent, email, prompt, **kw):
        last = ev
    return last
