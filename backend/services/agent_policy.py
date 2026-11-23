"""Hard rules for what agents may send — enforced in code, not only in prompts.

Warehouse team rule (2026-10-14): company data never leaves RP tech. So every
email / ticket an agent proposes or an approver sends may only go to
@rptechindia.com addresses. Checked at three points, each on its own:
    agent_tools.propose_email   the model's draft is refused (it sees the reason)
    agent_store.add_approval    nothing with an outside recipient enters Approvals
                                (also covers scheduled reports' email_to)
    agent_actions.execute       last check right before SMTP, so an item queued
                                earlier or edited in the database still can't go out
Every block is logged (app log + agent_policy_blocks table in agent_store).
"""
from __future__ import annotations

import logging
import re

logger = logging.getLogger("apex.agent_policy")

ALLOWED_EMAIL_DOMAINS = {"rptechindia.com"}
SEND_KINDS = {"email", "ticket"}            # approval kinds that reach people

# exactly one "@", no spaces/brackets/commas, so "a@rptechindia.com <x@gmail.com>" can't sneak through
_ADDR_RE = re.compile(r"^[A-Za-z0-9._%+'\-]+@([A-Za-z0-9\-]+(?:\.[A-Za-z0-9\-]+)+)$")


class PolicyError(Exception):
    """An action that breaks a hard rule. Never retried, never sent."""


def blocked_recipients(addresses) -> list[str]:
    """Addresses that are not plain @rptechindia.com mailboxes (subdomains and look-alikes too)."""
    bad = []
    for a in addresses or []:
        s = str(a).strip()
        m = _ADDR_RE.match(s)
        if not m or m.group(1).lower() not in ALLOWED_EMAIL_DOMAINS:
            bad.append(s)
    return bad


def check_recipients(addresses, *, where, agent_id="", requested_by="", run_id=""):
    """Raise PolicyError (and log it) if any recipient is outside RP tech."""
    bad = blocked_recipients(addresses)
    if not addresses:
        raise PolicyError("no recipients")
    if bad:
        logger.warning("[Policy] BLOCKED outside recipient(s) at %s: agent=%s by=%s run=%s to=%s",
                       where, agent_id, requested_by, (run_id or "")[:8], bad)
        try:
            from services import agent_store
            agent_store.log_policy_block(where, agent_id, requested_by, run_id, "external_recipient", bad)
        except Exception:
            logger.exception("[Policy] could not store the block record")
        allowed = ", ".join("@" + d for d in sorted(ALLOWED_EMAIL_DOMAINS))
        raise PolicyError(f"blocked: company data may only be sent to {allowed} addresses "
                          f"(not allowed: {', '.join(bad[:5])})")
