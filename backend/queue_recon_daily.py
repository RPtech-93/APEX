"""Put the PENDING mails of one Recon API recon into Apex Approvals (no chat needed).

The daily HP SAP job (recon project, src/hp_sap_daily.py, cron 10:00) queues its summary mail only in the
Recon API's own approvals.db; Apex Approvals got mails only from chat runs, so the daily mail was never
visible. The job now calls this right after it queues the mail:

    venv/bin/python queue_recon_daily.py HPSAP-30112026-73c620

requested_by = the mail's from_email in the Recon API (the approver who "prepared" it), which must be an
Apex user - only that person can approve it (recon_tools._can_decide). Approve & send / Reject in Apex is
mirrored to the Recon API by the hook in services/recon_tools.py, exactly like mails from chat.
Running it twice is safe: mails already in Apex are skipped. Exit code 0 = queued (or already there).
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: F401,E402  (loads backend/.env: RECON_API_URL, RECON_API_KEY, APEX_AGENT_DB ...)

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

import services.rbac_service as rbac  # noqa: E402

rbac.init_rbac(db_path=os.getenv("RBAC_DB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "rbac.db"))


def main(argv) -> int:
    if len(argv) != 1 or not argv[0].strip():
        print("usage: queue_recon_daily.py <recon_id>")
        return 2
    recon_id = argv[0].strip()
    from services import recon_tools
    mails = recon_tools._api("GET", "/approvals", params={"status": "PENDING", "recon_id": recon_id}).json()
    if not mails:
        print(f"No PENDING mail for {recon_id} in the Recon API ({recon_tools.RECON_API_URL}) - nothing to queue.")
        return 1
    emails = {(m.get("from_email") or "").strip().lower() for m in mails}
    if len(emails) != 1 or not next(iter(emails)):
        print(f"{recon_id}: mails have no single from_email ({sorted(emails)}) - not queued.")
        return 1
    email = emails.pop()
    if not rbac.get_user(email):
        print(f"{recon_id}: {email} is not an Apex user - not queued (nobody could approve it).")
        return 1
    waiting = recon_tools.queue_in_apex(recon_id, {"email": email, "run_id": None})
    print(f"{recon_id}: {waiting} mail(s) waiting in Apex Approvals for {email}.")
    return 0 if waiting else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
