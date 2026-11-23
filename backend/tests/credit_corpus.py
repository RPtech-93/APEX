"""Credit Agent regression corpus — every real partner PDF we have, checked against its own printed totals.

    venv/bin/python -m tests.credit_corpus run  [--limit N] [--only TEXT] [--out results.json]
    venv/bin/python -m tests.credit_corpus compare BASELINE.json NEW.json
    venv/bin/python -m tests.credit_corpus golden NEW.json        # exact values for the hand-checked files

No hand-typed answers are needed for most files: a statement is "verified" when the code's checks pass
(assets / liabilities = printed Balance Sheet total, income − expenses = printed profit, PBT − tax = PAT).
The first run reads each PDF the way production does (text layer / OCR / second readings) and caches the
page texts it ended up using, so later runs are fast and re-test only the code (classification, units,
columns, grouping). `compare` lists every file that got worse — a change is not deployed while that list
is non-empty. Hand-checked files (tests/fixtures/credit_corpus_golden.json) must match to ₹100.
"""
import argparse
import glob
import hashlib
import json
import os
import sys
import time
import traceback

ROOTS = [
    "/home/admin/Downloads/OneDrive_2026-07-27/DEMO PDF",
    "/home/admin/apex/credit_complaints",
    "/home/admin/credit_pdfs",
]
CACHE = "/home/admin/apex/credit_corpus/cache"
RESULTS = "/home/admin/apex/credit_corpus/results"
GOLDEN = os.path.join(os.path.dirname(__file__), "fixtures", "credit_corpus_golden.json")
TOL = 100.0


def corpus_files():
    seen, out = set(), []
    for root in ROOTS:
        for f in sorted(glob.glob(os.path.join(root, "**", "*.pdf"), recursive=True)):
            raw = open(f, "rb").read()
            h = hashlib.sha1(raw).hexdigest()[:16]
            if h in seen:
                continue
            seen.add(h)
            out.append((f, h))
    return out


def _status(y):
    from services.credit_financials import passed
    checks = [c for c in y.checks]
    if not checks:
        return "no checks"
    if all(passed(c[1]) for c in checks):
        return "verified"
    if any(c[1] == "FAIL" for c in checks):
        return "FAIL"
    return "not checked"


def run_one(path, h, model):
    from services import credit_financials as cf
    raw = open(path, "rb").read()
    name = os.path.basename(path)
    cache = os.path.join(CACHE, h + ".json")
    t0 = time.time()
    if os.path.exists(cache):
        c = json.load(open(cache))
        d = cf.extract_document(raw, name, model, pages=c["pages"])
        d.how = c["how"] + " (cached)"
    else:
        d = cf.extract_document(raw, name, model)
        os.makedirs(CACHE, exist_ok=True)
        json.dump({"pages": d.pages, "how": d.how, "file": path}, open(cache, "w"))
    rec = {"file": path, "hash": h, "secs": round(time.time() - t0, 1), "how": d.how, "company": d.company,
           "unit": d.unit, "fy": d.fy_current, "years": {}, "notes": d.notes[:12]}
    for co in cf.build_companies([d]):
        for y in co["years"]:
            rec["years"][cf.fy_label(y.fy)] = {
                "status": _status(y), "has_bs": y.has_bs, "has_pl": y.has_pl,
                "checks": [list(c[:3]) for c in y.checks],
                "values": {k: round(v, 2) for k, v in y.values.items()}}
    statuses = [y["status"] for y in rec["years"].values()]
    rec["status"] = ("NO DATA" if not statuses else "verified" if all(s == "verified" for s in statuses)
                     else "FAIL" if "FAIL" in statuses else "partial")
    return rec


def cmd_run(a):
    from app import create_app
    files = corpus_files()
    if a.only:
        files = [(f, h) for f, h in files if a.only.lower() in f.lower()]
    if a.limit:
        files = files[:a.limit]
    os.makedirs(RESULTS, exist_ok=True)
    out = a.out or os.path.join(RESULTS, time.strftime("%Y%m%d_%H%M") + ".json")
    done = {}
    if os.path.exists(out):                     # resume an interrupted run
        done = {r["hash"]: r for r in json.load(open(out))}
    app = create_app()
    with app.app_context():
        for i, (f, h) in enumerate(files, 1):
            if h in done:
                continue
            try:
                rec = run_one(f, h, a.model)
            except Exception as exc:
                rec = {"file": f, "hash": h, "status": "ERROR", "error": f"{type(exc).__name__}: {exc}",
                       "trace": traceback.format_exc()[-1500:], "years": {}}
            done[h] = rec
            json.dump(list(done.values()), open(out, "w"), indent=1)
            print(f"[{i}/{len(files)}] {rec['status']:9s} {rec.get('secs', '-'):>6}s  {os.path.basename(f)}", flush=True)
    summary(list(done.values()))
    print("results:", out)


def summary(recs):
    from collections import Counter
    c = Counter(r["status"] for r in recs)
    n = len(recs) or 1
    print(f"\n{len(recs)} files: " + ", ".join(f"{k} {v} ({100 * v / n:.0f}%)" for k, v in c.most_common()))


def _key(r):
    return r["hash"]


def cmd_compare(a):
    """Every file that got worse between two runs: status down, or a value of a verified year changed."""
    rank = {"verified": 3, "partial": 2, "FAIL": 1, "NO DATA": 0, "ERROR": 0}
    base = {_key(r): r for r in json.load(open(a.baseline))}
    new = {_key(r): r for r in json.load(open(a.new))}
    worse, better, changed = [], [], []
    for k, n in new.items():
        b = base.get(k)
        if not b:
            continue
        if rank.get(n["status"], 0) < rank.get(b["status"], 0):
            worse.append((b["status"], n["status"], n["file"]))
        elif rank.get(n["status"], 0) > rank.get(b["status"], 0):
            better.append((b["status"], n["status"], n["file"]))
        for fy, by in b.get("years", {}).items():
            ny = n.get("years", {}).get(fy)
            if by["status"] != "verified" or not ny:
                continue
            for f, v in by["values"].items():
                if abs(ny["values"].get(f, 0.0) - v) > TOL:
                    changed.append((n["file"], fy, f, v, ny["values"].get(f)))
    summary(list(base.values()))
    summary(list(new.values()))
    print(f"\nBETTER {len(better)}")
    for x in better:
        print("  +", *x)
    print(f"WORSE {len(worse)}")
    for x in worse:
        print("  -", *x)
    print(f"VALUES CHANGED in previously verified years {len(changed)}")
    for x in changed[:60]:
        print("  ~", *x)
    bad = cmd_golden(a.new, quiet=True)
    if worse or changed or bad:
        print("\nREGRESSION — do not deploy")
        sys.exit(1)
    print("\nno regression")


def cmd_golden(path, quiet=False):
    if not os.path.exists(GOLDEN):
        return 0
    golden = json.load(open(GOLDEN))
    recs = {os.path.basename(r["file"]): r for r in json.load(open(path))}
    bad = 0
    for fname, years in golden.items():
        r = recs.get(fname)
        for fy, vals in years.items():
            got = (r or {}).get("years", {}).get(fy, {}).get("values", {})
            for f, v in vals.items():
                if abs(got.get(f, 0.0) - v) > TOL:
                    bad += 1
                    print(f"  GOLDEN MISMATCH {fname} {fy} {f}: expected {v:,.2f} got {got.get(f)}")
    if not quiet or bad:
        print(f"golden: {bad} mismatches")
    return bad


def main():
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--limit", type=int)
    r.add_argument("--only")
    r.add_argument("--out")
    r.add_argument("--model", default="qwen3-coder:30b")
    c = sub.add_parser("compare")
    c.add_argument("baseline")
    c.add_argument("new")
    g = sub.add_parser("golden")
    g.add_argument("new")
    a = p.parse_args()
    if a.cmd == "run":
        cmd_run(a)
    elif a.cmd == "compare":
        cmd_compare(a)
    else:
        cmd_golden(a.new)


if __name__ == "__main__":
    main()
