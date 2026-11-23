"""Agent background worker — runs scheduled / event agent jobs (services/agent_runner.py).

Run ONE per environment under pm2, from this backend folder, with the same
REDIS_DB as that environment's gunicorn:
    pm2 start venv/bin/python --name apex-staging-agent-worker --cwd <backend> -- agent_worker.py
(staging: REDIS_DB=14). It does not start Flask or the digest scheduler.
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: F401  (loads backend/.env)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

import services.rbac_service as rbac  # noqa: E402

rbac.init_rbac(db_path=os.getenv("RBAC_DB") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "rbac.db"))

from services import agent_runner  # noqa: E402

if __name__ == "__main__":
    agent_runner.work_forever()
