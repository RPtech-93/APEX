"""Live check of the Warehouse agent's order tracker on STAGING (served model + real SAP, read-only).

    venv/bin/python tests/warehouse_orders_live.py [out.json]

Each question goes to /assistant/stream as a Warehouse-team test user with a fresh chat.
Every date in the answer is compared with the /api/wh/order-status JSON for that document
(wh_dispatch.order_status — the same code), in any date format; every timeline date from the
API must also appear in the answer.
"""
import json
import re
import subprocess
import sys

import requests

sys.path.insert(0, ".")
from dotenv import load_dotenv  # noqa: E402

load_dotenv(".env")
from services import agent_engine, warehouse_orders, wh_dispatch  # noqa: E402

BASE = "http://127.0.0.1:8025"
USER = "apex-test-plain@rptechindia.com"      # staging test identity, team Warehouse while testing
USE_CASE = "agent:warehouse"

CASES = [  # (question, doc for the API comparison or None, kind)
    ("Where is DO 8003921168?", "8003921168", "doc"),
    ("What is the status of delivery 8003908114?", "8003908114", "doc"),
    ("Track DO 8003916978 please", "8003916978", "doc"),
    ("Where is invoice 2002064884?", "2002064884", "doc"),
    ("Status of invoice 2002063289", "2002063289", "doc"),
    ("Has invoice 2002064793 been dispatched?", "2002064793", "doc"),
    ("Where is ODN S2701728404 stuck?", "S2701728404", "doc"),
    ("DO 8003916978 kahan atka hai?", "8003916978", "doc"),
    ("Where is DO 8009999999?", "8009999999", "unknown"),
    ("Status of DO 1;DROP", None, "garbage"),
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
    return done.get("clean", ""), steps


def api_dates(res):
    blob = json.dumps(res)
    return {ymd for ymd, _ in agent_engine._dates(blob)}


def timeline_dates(res):
    return {tuple(map(int, s["date"].split("-"))) for s in res["timeline"] if s.get("date")}


def check(q, doc, kind):
    answer, tools = ask(q)
    a_dates = {ymd for ymd, _ in agent_engine._dates(answer)}
    row = {"question": q, "tools": tools, "answer": answer}
    if kind == "garbage":
        row["stuck_at_api"] = "(refused)"
        row["dates_match"] = not a_dates
        row["checks"] = {"refused": bool(re.search(r"refused", answer, re.I)),
                         "order_status_called": any("order_status" in t for t in tools),
                         "no_expansion": not re.search(r"\bDO\s*\(", answer)}
        row["pass"] = all(row["checks"].values()) and not a_dates
        return row
    try:
        res = wh_dispatch.order_status(doc)
    except wh_dispatch.NotFound:
        row["stuck_at_api"] = "(not found)"
        row["dates_match"] = not a_dates
        row["pass"] = warehouse_orders.NOT_FOUND.lower() in answer.lower() and not a_dates
        return row
    known, need = api_dates(res), timeline_dates(res)
    extra, missing = sorted(a_dates - known), sorted(need - a_dates)
    stuck = res["stuck_at"]
    label = warehouse_orders.LABELS[stuck] if stuck else None
    row["stuck_at_api"] = stuck
    row["dates_match"] = not extra and not missing
    row["date_problems"] = {"not_in_api": extra, "api_dates_missing": missing}
    ok_stuck = (label is None and re.search(r"nothing missing|all .*done|every step", answer, re.I)) or \
               (label and label.lower().split(" (")[0] in answer.lower())
    ok_disp = "not available in sap (wms)" in answer.lower()
    pgi = next(s for s in res["timeline"] if s["step"] == "pgi")
    dcr = next(s for s in res["timeline"] if s["step"] == "do_created")
    back = pgi["done"] and pgi["date"] < dcr["date"]
    ok_back = (not back) or "back-dated" in answer.lower() or "backdated" in answer.lower()
    row["checks"] = {"stuck_named": bool(ok_stuck), "dispatched_phrase": ok_disp, "back_dated": ok_back,
                     "order_status_called": any("order_status" in t for t in tools),
                     "no_source_line": not re.search(r"^\W*sources?\b", answer, re.I | re.M),
                     "no_dispatch_guess": not re.search(r"(not yet|has been|was|been|already) dispatched", answer, re.I)}
    if re.search(r"\b(kahan|kya|hai|atka)\b", q, re.I):        # Hinglish: the code-built line, nothing invented
        pre = answer.split(" - status in SAP:")[0].rsplit("\n", 1)[0].strip()
        row["checks"]["hinglish_line_from_tool"] = pre == (
            f"Yeh {label} step par atka hai." if label else
            "SAP mein koi step missing nahi hai; dispatch ki jaankari SAP mein nahi hai (WMS).")
    row["pass"] = row["dates_match"] and all(row["checks"].values())
    return row


if __name__ == "__main__":
    out = []
    for q, doc, kind in CASES:
        row = check(q, doc, kind)
        out.append(row)
        print("=" * 100, f"\nQ: {q}\nAPI stuck_at: {row['stuck_at_api']} | dates match: {row['dates_match']} "
              f"| pass: {row['pass']} {row.get('checks', '')} {row.get('date_problems', '')}\nTOOLS: {row['tools']}\n"
              f"A: {row['answer']}", flush=True)
    if len(sys.argv) > 1:
        with open(sys.argv[1], "w") as f:
            json.dump(out, f, indent=1, ensure_ascii=False)
    print("\nPASSED", sum(r["pass"] for r in out), "of", len(out))
