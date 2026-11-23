"""Live check of the Warehouse agent's SOP answers on STAGING (uses the served model).

    venv/bin/python tests/warehouse_sop_live.py [out.json]

Posts each question to /assistant/stream as a Warehouse-team test user (fresh chat
history each time) and prints answer + which tool calls ran. Judge correctness by
reading the answers against knowledge/warehouse/passages_*.md.
"""
import json
import subprocess
import sys

import requests

BASE = "http://127.0.0.1:8025"
USER = "apex-test-plain@rptechindia.com"      # staging test identity, team Warehouse while testing
USE_CASE = "agent:warehouse"

QUESTIONS = [
    "What happens if goods are short on a domestic inbound?",
    "When is M2M done?",
    "How often does WMS pull DO details at month-end?",
    "What does the packer scan?",
    "How are returns handled?",
    "What is the dock-to-stock target?",
    "How do we calculate inventory accuracy?",
    "What happens if stock is not available when an SO is released?",
    "When is the e-way bill created and who updates the docket status to Dispatched?",
    "What is the overtime policy for warehouse staff?",          # not in the documents
    "What is the maximum weight a forklift can lift?",           # not in the documents
    "What is the daily dispatch cut-off time for same-day shipping?",   # not in the documents
]


def ask(q):
    subprocess.run(["redis-cli", "-n", "14", "del", f"conv:{USER}:{USE_CASE}"], capture_output=True)
    r = requests.post(f"{BASE}/assistant/stream", json={"input": q, "use_case": USE_CASE},
                      headers={"X-User-Email": USER}, stream=True, timeout=300)
    steps, done = [], {}
    for line in r.iter_lines(decode_unicode=True):
        if not line or not line.startswith("data: "):
            continue
        ev = json.loads(line[6:])
        if "step" in ev and ev["step"].startswith("Using"):
            steps.append(ev["step"])
        if ev.get("done"):
            done = ev
    return {"question": q, "answer": done.get("clean", ""), "tools": steps, "run_id": done.get("run_id")}


if __name__ == "__main__":
    out = []
    for q in QUESTIONS:
        res = ask(q)
        out.append(res)
        print("=" * 100, "\nQ:", q, "\nTOOLS:", res["tools"], "\nA:", res["answer"], flush=True)
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
