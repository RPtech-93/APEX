"""Team-based agents, defined in backend/agents_config.yaml.

Who sees an agent is decided here, server-side, from the user's role and team
in rbac.db — never from anything the browser sends.
"""
from __future__ import annotations

import logging
import os
import threading

import yaml

import services.rbac_service as rbac

logger = logging.getLogger("apex.agents")

CONFIG_PATH = os.getenv(
    "APEX_AGENTS_CONFIG",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "agents_config.yaml"),
)
REQUIRED = ("id", "name", "teams", "model")
_DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")

_lock = threading.Lock()
_cache = {"mtime": None, "agents": []}


def _validate(raw) -> list[dict]:
    agents, seen = [], set()
    for i, a in enumerate((raw or {}).get("agents") or []):
        if not isinstance(a, dict):
            logger.error("[Agents] entry #%d is not a mapping — skipped", i)
            continue
        # teams: [] is valid = only the full_access_roles (default admin/developer/tester) + grants
        missing = [k for k in REQUIRED if (a.get(k) is None if k == "teams" else not a.get(k))]
        if not (a.get("instructions") or a.get("system_prompt")):
            missing.append("instructions")
        if missing:
            logger.error("[Agents] entry #%d (%s) missing %s — skipped", i, a.get("id"), ", ".join(missing))
            continue
        aid = str(a["id"]).strip().lower()
        if aid in seen:
            logger.error("[Agents] duplicate id %r — later entry skipped", aid)
            continue
        seen.add(aid)
        teams = a["teams"] if isinstance(a["teams"], list) else [a["teams"]]   # [] = admins only
        agents.append({
            "id": aid,
            "name": str(a["name"]),
            "description": str(a.get("description") or ""),
            "teams": [str(t).strip() for t in teams if str(t).strip()],
            "enabled": a.get("enabled", True) is not False,
            # where the UI shows the agent: "general" = a toggle on the General chat page (default),
            # "utilities" = its own page under Utilities in the side menu
            "placement": "utilities" if str(a.get("placement") or "").strip().lower() == "utilities" else "general",
            "model": str(a["model"]),
            "tools": [str(t) for t in (a.get("tools") or [])],
            "starter_prompts": [str(p) for p in (a.get("starter_prompts") or [])],
            "badge": str(a.get("badge") or a["name"]),
            "learning": a.get("learning", False) is True,
            # approvers: [] = default rule (requester or an admin); a list = ONLY these people
            "approvers": [str(e).strip().lower() for e in (a.get("approvers") or []) if str(e).strip()],
            # full_access_roles: roles that get this agent with no team / grant. None = the default
            # rbac.TEAM_ADMIN_ROLES (admin, developer, tester); e.g. [admin] = only admins automatically.
            "full_access_roles": (None if a.get("full_access_roles") is None else
                                  [str(r).strip() for r in (a.get("full_access_roles") if isinstance(a.get("full_access_roles"), list)
                                                            else [a.get("full_access_roles")]) if str(r).strip()]),
            # require_tool: true = an answer to a real question must come from a tool (agent_engine guard);
            # greetings / thanks / "what can you do" are the only answers allowed without one
            "require_tool": a.get("require_tool", False) is True,
            # general_chat: {data_words: [...]} = with require_tool, a general / conceptual question
            # (decided by code, agent_engine.is_general_question) is answered WITHOUT tools
            "general_chat": ({k: [str(w).strip().lower() for w in
                                  ((a.get("general_chat") if isinstance(a.get("general_chat"), dict) else {}).get(k) or [])
                                  if str(w).strip()] for k in ("data_words", "result_words")}
                             if isinstance(a.get("general_chat"), dict) or a.get("general_chat") is True else None),
            "system_prompt": str(a.get("instructions") or a["system_prompt"]).strip(),
            "schedules": _jobs(aid, a.get("schedules"), "schedule"),
            "events": _jobs(aid, a.get("events"), "event"),
            # guided_tasks: clickable task tree shown on the agent page (BOS Agent, services/bos_tasks.py)
            "guided_tasks": a.get("guided_tasks") if isinstance(a.get("guided_tasks"), list) else [],
            # fixed_replies: [{match: regex, unless?: regex, reply: text}] - decided by code before the model
            # (agent_engine.fixed_reply); first match wins, searched in the lower-cased message
            "fixed_replies": [r for r in (a.get("fixed_replies") or []) if isinstance(r, dict)
                              and r.get("match") and r.get("reply")] if isinstance(a.get("fixed_replies"), list) else [],
        })
    return agents


def _jobs(aid, raw, kind) -> list[dict]:
    """Background jobs of one agent (services/agent_runner.py). A bad job is
    skipped and logged; the agent itself still loads.

      schedules: - {id, at: "HH:MM" (IST), days: [mon, ...] (default every day),
                    prompt, run_as: email, email_to: [..] (optional draft for approval)}
      events:    - {id, on: "<event name>", prompt, run_as, email_to}
                   the prompt may use {placeholders} filled from the event's data
    """
    jobs = []
    for j in raw or []:
        if not isinstance(j, dict) or not j.get("id") or not j.get("prompt") or not j.get("run_as"):
            logger.error("[Agents] %s: %s entry needs id, prompt, run_as — skipped: %r", aid, kind, j)
            continue
        job = {"id": str(j["id"]), "kind": kind, "prompt": str(j["prompt"]).strip(),
               "run_as": str(j["run_as"]).strip().lower(),
               "email_to": [str(e).strip() for e in (j.get("email_to") or []) if str(e).strip()],
               "enabled": j.get("enabled", True) is not False}
        if kind == "schedule":
            at = str(j.get("at") or "")
            days = [str(d).strip().lower()[:3] for d in (j.get("days") or _DAYS)]
            try:
                hh, mm = (int(x) for x in at.split(":"))
                assert 0 <= hh < 24 and 0 <= mm < 60 and days and all(d in _DAYS for d in days)
            except Exception:
                logger.error("[Agents] %s: schedule %s needs at: HH:MM and valid days — skipped", aid, job["id"])
                continue
            job.update(at=f"{hh:02d}:{mm:02d}", days=days)
        else:
            if not j.get("on"):
                logger.error("[Agents] %s: event %s needs on: <event name> — skipped", aid, job["id"])
                continue
            job["on"] = str(j["on"]).strip()
        jobs.append(job)
    return jobs


def uses_engine(agent: dict) -> bool:
    """True when the agent has tools the engine can call (services/agent_tools.py).
    Agents without any (e.g. Credit, whose tools are code pipelines) chat as before."""
    from services import agent_tools
    return bool(agent_tools.specs_for(agent["tools"]))


def all_agents() -> list[dict]:
    """Every valid agent in the config (re-read when the file changes)."""
    try:
        mtime = os.path.getmtime(CONFIG_PATH)
    except OSError:
        logger.warning("[Agents] config not found: %s", CONFIG_PATH)
        return []
    with _lock:
        if _cache["mtime"] != mtime:
            try:
                with open(CONFIG_PATH, encoding="utf-8") as f:
                    _cache["agents"] = _validate(yaml.safe_load(f))
                logger.info("[Agents] loaded %d agent(s) from %s", len(_cache["agents"]), CONFIG_PATH)
            except Exception as exc:
                # keep serving the last good config rather than dropping every agent
                logger.error("[Agents] could not read %s: %s", CONFIG_PATH, exc)
            _cache["mtime"] = mtime
        return list(_cache["agents"])


def _can_use(agent: dict, user, grants: frozenset = frozenset()) -> bool:
    if not agent["enabled"] or user is None or user.status != "active":
        return False
    if via_role(agent, user.role):
        return True
    if agent.get("id") in grants:                               # given from Admin → Access (services/page_access.py)
        return True
    return via_team(agent, user)


def via_role(agent: dict, role: str) -> bool:
    """The role rule alone: this role gets the agent without a team or grant."""
    roles = agent.get("full_access_roles")
    return role in (rbac.TEAM_ADMIN_ROLES if roles is None else set(roles))


def via_team(agent: dict, user) -> bool:
    """The team rule alone: the agent's teams include one of the user's teams (or "*")."""
    allowed = {t.lower() for t in agent["teams"]}
    mine = {t.lower() for t in rbac.user_teams(user.team)}      # a user may be in several teams
    return "*" in allowed or bool(mine & allowed)


def agents_for(email: str) -> list[dict]:
    """Agents this user may see and use: team rule + per-user grants."""
    user = rbac.get_user(email) if email else None
    grants = frozenset()
    if user is not None:
        try:
            from services import page_access
            grants = frozenset(page_access.agent_grants(user.id))
        except Exception as exc:                                # grants unreadable → team rule still works
            logger.error("[Agents] could not read access grants for %s: %s", email, exc)
    return [a for a in all_agents() if _can_use(a, user, grants)]


def get_agent_for(email: str, agent_id: str) -> dict | None:
    """The agent if this user may use it, else None (unknown and forbidden look the same)."""
    agent_id = (agent_id or "").strip().lower()
    return next((a for a in agents_for(email) if a["id"] == agent_id), None)


def public_view(agent: dict) -> dict:
    """What the browser gets — no system prompt."""
    view = {k: agent[k] for k in ("id", "name", "description", "starter_prompts", "model", "tools", "badge", "learning",
                                  "placement")}
    view["schedules"] = [{k: j[k] for k in ("id", "at", "days") if k in j} for j in agent["schedules"]]
    view["guided_tasks"] = agent.get("guided_tasks") or []
    return view


def configured_teams() -> list[str]:
    """Teams named in the config (for the Admin page's team picker)."""
    return sorted({t for a in all_agents() for t in a["teams"] if t != "*"}, key=str.lower)


# ── Chat integration (blueprints/assistant.py) ───────────────────────────────
# An agent chat is the use_case "agent:<id>": history, follow-up files and the
# generation queue key off use_case already, so each agent gets its own thread.
USE_CASE_PREFIX = "agent:"


def agent_id_of(use_case: str) -> str | None:
    """'agent:credit' -> 'credit'; None for every other use_case."""
    uc = use_case.strip().lower() if isinstance(use_case, str) else ""
    return uc[len(USE_CASE_PREFIX):] if uc.startswith(USE_CASE_PREFIX) else None


def get_agent(agent_id: str) -> dict | None:
    """Enabled agent by id with NO access check — callers must have checked access first."""
    agent_id = (agent_id or "").strip().lower()
    return next((a for a in all_agents() if a["id"] == agent_id and a["enabled"]), None)
