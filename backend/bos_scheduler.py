"""BOS Agent user schedules ONLY (services/bos_tasks.py) - PRODUCTION, 2026-12-09.

Prod has no agent worker. Starting agent_worker.py would also switch on the other agents'
schedules (engine-test test-report, warehouse daily-low-stock), so this process runs nothing
but bos_tasks.tick() every 20 s. Start from this backend folder:
    pm2 start venv/bin/python --name apex-bos-scheduler --cwd <backend> -- bos_scheduler.py
"""
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: F401,E402  (loads backend/.env: HANA, SMTP, RECON_API_URL)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("bos_scheduler")

import services.rbac_service as rbac  # noqa: E402

rbac.init_rbac(db_path=os.getenv("RBAC_DB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "rbac.db"))

from services import bos_tasks  # noqa: E402

if __name__ == "__main__":
    log.info("BOS schedules loop started (db %s)", bos_tasks.DB_PATH)
    while True:
        try:
            bos_tasks.tick()
        except Exception:
            log.exception("BOS schedules tick failed")
        time.sleep(20)
