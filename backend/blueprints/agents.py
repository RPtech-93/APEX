"""Team-based agents API — which agents the signed-in user may use.

Visibility comes from services/agents.py (role + team in rbac.db); the
X-User-Role header is deliberately ignored here.
"""
from __future__ import annotations

from flask import Blueprint, jsonify

from services import agents
from services.rbac_decorators import current_identity, login_required

agents_bp = Blueprint("agents", __name__)


@agents_bp.route("/agents")
@login_required
def list_agents():
    email, _ = current_identity()
    return jsonify({"agents": [agents.public_view(a) for a in agents.agents_for(email)]})


@agents_bp.route("/agents/<agent_id>")
@login_required
def get_agent(agent_id):
    email, _ = current_identity()
    agent = agents.get_agent_for(email, agent_id)
    if not agent:
        return jsonify({"error": "Agent not found"}), 404
    return jsonify(agents.public_view(agent))


# ── Approvals (services/agent_actions.py) ────────────────────────────────────
# Agents only propose actions; nothing is sent until a person approves it here.
from flask import request

from services import agent_actions, agent_store


@agents_bp.route("/agents/approvals")
@login_required
def list_approvals():
    email, _ = current_identity()
    status = request.args.get("status") or None
    mine_only = not agent_actions.can_see_all(email)
    items = agent_store.list_approvals(status=status, requested_by=email if mine_only else None)
    if mine_only:   # named approvers also see the items of the agents they approve
        seen = {it["id"] for it in items}
        for aid in agent_actions.approver_agent_ids(email):
            items += [it for it in agent_store.list_approvals(status=status, agent_id=aid) if it["id"] not in seen]
        items.sort(key=lambda it: it["created_at"], reverse=True)
    for it in items:
        it["can_decide"] = it["status"] == "pending" and agent_actions.can_decide(it, email)
    return jsonify({"approvals": items, "scope": "mine" if mine_only else "all"})


@agents_bp.route("/agents/approvals/<aid>/<decision>", methods=["POST"])
@login_required
def decide_approval(aid, decision):
    email, _ = current_identity()
    if decision not in ("approve", "reject"):
        return jsonify({"error": "decision must be approve or reject"}), 400
    item = agent_store.get_approval(aid)
    if not item or not (agent_actions.can_see_all(email) or item["requested_by"].lower() == email.lower()
                        or item["agent_id"] in agent_actions.approver_agent_ids(email)):
        return jsonify({"error": "Not found"}), 404
    if not agent_actions.can_decide(item, email):
        return jsonify({"error": "You can't decide this item"}), 403
    if not agent_store.claim_approval(aid, "approved" if decision == "approve" else "rejected", email):
        return jsonify({"error": f"Already {agent_store.get_approval(aid)['status']}"}), 409
    if decision == "reject":
        agent_actions.rejected(item, email)
        return jsonify({"status": "rejected"})
    status, result = agent_actions.execute(item, email)
    return jsonify({"status": status, "result": result})


# ── Reports from background jobs + run log ───────────────────────────────────
@agents_bp.route("/agents/reports")
@login_required
def list_reports():
    email, _ = current_identity()
    ids = [a["id"] for a in agents.agents_for(email)]
    return jsonify({"reports": agent_store.list_reports(ids, limit=int(request.args.get("limit", 50)))})


@agents_bp.route("/agents/runs")
@login_required
def list_runs():
    email, _ = current_identity()
    if not agent_actions.can_see_all(email):
        return jsonify({"error": "Admins only"}), 403
    runs = agent_store.recent_runs(limit=int(request.args.get("limit", 50)), agent_id=request.args.get("agent"))
    return jsonify({"runs": runs})


@agents_bp.route("/agents/runs/<run_id>")
@login_required
def get_run(run_id):
    email, _ = current_identity()
    if not agent_actions.can_see_all(email):
        return jsonify({"error": "Admins only"}), 403
    return jsonify({"tool_calls": agent_store.tool_calls_for(run_id)})


# ── Background runner (services/agent_runner.py, process agent_worker.py) ─────
@agents_bp.route("/agents/runner/status")
@login_required
def runner_status():
    email, _ = current_identity()
    if not agent_actions.can_see_all(email):
        return jsonify({"error": "Admins only"}), 403
    from services import agent_runner
    return jsonify(agent_runner.status())


@agents_bp.route("/agents/<agent_id>/jobs/<job_id>/run", methods=["POST"])
@login_required
def run_job_now(agent_id, job_id):
    """Queue a schedule / event job now (admins) — same path as the timed run."""
    email, _ = current_identity()
    if not agent_actions.can_see_all(email):
        return jsonify({"error": "Admins only"}), 403
    agent = agents.get_agent_for(email, agent_id)
    if not agent or not any(j["id"] == job_id for j in agent["schedules"] + agent["events"]):
        return jsonify({"error": "Job not found"}), 404
    from services import agent_runner
    data = (request.get_json(silent=True) or {}).get("data") or {}
    qid = agent_runner.enqueue_job(agent["id"], job_id, "manual" if not data else "event", data, email)
    return jsonify({"queued": qid, **agent_runner.status()})


@agents_bp.route("/agents/events/<name>", methods=["POST"])
@login_required
def emit_event(name):
    """Fire an event by hand (admins). Code inside Apex calls agent_runner.emit_event() directly."""
    email, _ = current_identity()
    if not agent_actions.can_see_all(email):
        return jsonify({"error": "Admins only"}), 403
    from services import agent_runner
    qids = agent_runner.emit_event(name, (request.get_json(silent=True) or {}).get("data") or {}, email)
    return jsonify({"queued": qids})
