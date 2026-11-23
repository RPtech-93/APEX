"""Tools the agent engine (services/agent_engine.py) lets the model call.

Each tool = name + description + JSON-schema parameters + a Python function.
An agent may only call the tools named in its agents_config.yaml entry.

kind
  "read"     looks things up; never changes anything anywhere
  "propose"  only adds an item to the Approvals list (services/agent_store);
             nothing leaves Apex until a person clicks Approve
Any other kind is refused by the engine (ALLOWED_KINDS) — write tools are not
enabled yet.

Rule for every tool: all arithmetic happens here in Python and the result
carries the finished figures. The model only picks the tool and phrases the
answer; it is told never to produce a number that is not in a tool result.
"""
from __future__ import annotations

import ast
import logging
import operator
import re

logger = logging.getLogger("apex.agent_tools")

ALLOWED_KINDS = {"read", "propose"}

_REGISTRY: dict[str, dict] = {}


class ToolError(Exception):
    """A problem the model should see and can react to (bad input, no access, no data)."""


def tool(name, description, parameters, kind="read", refusal_phrase=None):
    """refusal_phrase: the answer may only say this (e.g. "Not covered in the SOP...") after this
    tool actually ran in the same run — the engine sends the model back once otherwise."""
    def deco(fn):
        _REGISTRY[name] = {"name": name, "description": description, "parameters": parameters,
                           "kind": kind, "fn": fn, "refusal_phrase": refusal_phrase}
        return fn
    return deco


def get(name):
    return _REGISTRY.get(name)


def names():
    return sorted(_REGISTRY)


def specs_for(tool_names):
    """OpenAI-style tool list for the tools of one agent that exist and are allowed."""
    out = []
    for n in tool_names:
        t = _REGISTRY.get(n)
        if t and t["kind"] in ALLOWED_KINDS:
            out.append({"type": "function", "function": {
                "name": t["name"], "description": t["description"], "parameters": t["parameters"]}})
    return out


# ── calculate: so the model never does arithmetic in its head ────────────────
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: operator.pow,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"round": round, "abs": abs, "min": min, "max": max, "sum": lambda *a: sum(a)}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        left, right = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow) and abs(right) > 10:
            raise ToolError("exponent too large")
        return _OPS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS and not node.keywords:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise ToolError("only numbers, + - * / // % **, brackets and round/abs/min/max/sum are allowed")


@tool("calculate",
      "Exact arithmetic. Use this for EVERY sum, difference, percentage, ratio or average you "
      "mention that is not already in a tool result. Example expression: '(1520 - 1340) / 1340 * 100'.",
      {"type": "object", "properties": {
          "expression": {"type": "string", "description": "Arithmetic expression using numbers from tool results"}},
       "required": ["expression"]})
def calculate(args, ctx):
    expr = str(args.get("expression") or "").replace(",", "").strip()
    if not expr or len(expr) > 300:
        raise ToolError("give a short arithmetic expression")
    try:
        value = _eval(ast.parse(expr, mode="eval"))
    except ZeroDivisionError:
        raise ToolError("division by zero")
    except SyntaxError:
        raise ToolError("not a valid arithmetic expression")
    if isinstance(value, float):
        value = round(value, 4)
    return {"expression": expr, "result": value}


# ── resolve_period: exact dates from the server clock (services/date_context.py) ──
from services.date_context import RESOLVE_PERIOD_TOOL as _RP, resolve_period as _resolve_period


@tool("resolve_period", _RP["function"]["description"], _RP["function"]["parameters"])
def resolve_period(args, ctx):
    res = _resolve_period(str(args.get("text") or ""))
    if res.get("error"):
        raise ToolError(res["error"])
    ctx.setdefault("resolved_periods", []).append(res)    # checked by agent_engine before date-based tools
    return res


# ── propose_email: the only way an agent can get an email out ────────────────
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


@tool("propose_email",
      "Draft an email for a person to approve. It is NOT sent: it goes to the Approvals list in "
      "Apex and is sent only if someone clicks Approve. Tell the user it is waiting for approval.",
      {"type": "object", "properties": {
          "to": {"type": "array", "items": {"type": "string"}, "description": "Recipient email addresses"},
          "subject": {"type": "string"},
          "body": {"type": "string", "description": "Plain-text body; figures only from tool results"}},
       "required": ["to", "subject", "body"]},
      kind="propose")
def propose_email(args, ctx):
    from services import agent_store
    to = [str(a).strip() for a in (args.get("to") or []) if str(a).strip()]
    bad = [a for a in to if not _EMAIL_RE.match(a)]
    if not to or bad:
        raise ToolError(f"need valid recipient addresses (bad: {', '.join(bad) or 'none given'})")
    from services import agent_policy
    try:   # hard rule: only @rptechindia.com (checked again when queued and before sending)
        agent_policy.check_recipients(to, where="propose_email", agent_id=ctx["agent_id"],
                                      requested_by=ctx["email"], run_id=ctx["run_id"])
    except agent_policy.PolicyError as exc:
        raise ToolError(f"{exc}. Tell the user this email cannot be prepared; do not retry with that address.")
    subject = str(args.get("subject") or "").strip()[:200]
    body = str(args.get("body") or "").strip()
    if not subject or not body:
        raise ToolError("subject and body are required")
    aid = agent_store.add_approval(ctx["agent_id"], ctx["run_id"], ctx["email"], "email",
                                   f"Email: {subject}", {"to": to[:20], "subject": subject, "body": body[:20000]})
    return {"approval_id": aid, "status": "pending",
            "note": "Saved to Apex > Approvals. Nothing has been sent; a person must approve it first."}


# Agent-specific tools register themselves on import (e.g. the Warehouse demo).
def _load_plugins():
    for mod in ("services.warehouse_tools", "services.warehouse_sop", "services.recon_tools", "services.warehouse_orders",
                "services.warehouse_doccheck_tool"):
        try:
            __import__(mod)
        except ModuleNotFoundError as exc:
            if exc.name != mod:
                logger.error("[AgentTools] %s failed to import: %s", mod, exc)
        except Exception as exc:
            logger.error("[AgentTools] %s failed to import: %s", mod, exc)


_load_plugins()
