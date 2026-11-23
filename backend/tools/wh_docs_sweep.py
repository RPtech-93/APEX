"""Daily retention for Warehouse document-check uploads (staging): delete files older than 7 days.
Run by pm2:  pm2 start venv/bin/python --name apex-staging-wh-docs-sweep --cwd <backend> \
             --cron-restart "17 3 * * *" --no-autorestart -- tools/wh_docs_sweep.py
"""
import logging
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
from services import warehouse_doccheck  # noqa: E402

if __name__ == "__main__":
    n = warehouse_doccheck.sweep()
    logging.getLogger("apex.warehouse_doccheck").info("[DocCheck] daily sweep done: %d file(s) deleted", n)
