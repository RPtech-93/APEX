#!/usr/bin/env python3
"""Verify the Apex hardening deploy (2026-10-06) and the Ollama/vLLM switch (2026-10-07).

Run from anywhere:
    /home/admin/apex/apex-production/backend/venv/bin/python /home/admin/apex/apex-production/scripts/verify_hardening.py

Options:
    --backend ollama|vllm|both   which LLM backend(s) to run the model checks against (default both)
    --vllm-url URL               vLLM base URL to test (default VLLM_BASE_URL from backend/.env),
                                 e.g. the spark-60ea test instance http://192.168.200.11:8001
    --load                       also test the queue with 10 simultaneous chats (~1 min of GPU load
                                 per backend; run it when few people are using Apex)
    --temp-only                  run the model checks on temporary instances even for the backend
                                 production is on (tests code on disk before production is reloaded)

Every model check (chat finishes, Stop stops, one-at-a-time, queue, PDF extraction, model list)
runs once per backend. Production (127.0.0.1:8005) is used for whichever backend it is running;
for the other one a temporary Flask instance is started from the same code on 127.0.0.1:8015/8016
with LLM_BACKEND overridden, and stopped at the end — production is never restarted.
Talks to Flask as a throwaway test user, so no real user's chat history is touched.
"""
import argparse, atexit, json, os, random, re, signal, subprocess, sys, threading, time
import requests

ROOT = "/home/admin/apex/apex-production"
BACKEND_DIR = os.getenv("APEX_BACKEND_DIR", f"{ROOT}/backend")   # override only to test a staging copy
PY = f"{ROOT}/backend/venv/bin/python"
PROD = "http://127.0.0.1:8005"
FRONTEND = "http://127.0.0.1:3000"
TEST_USER = "apex-selftest@rptechindia.com"
LB_LOGS = {"ollama": "/home/admin/.pm2/logs/ollama-lb-out.log",
           "vllm": os.getenv("APEX_VLLM_LB_LOG", "/home/admin/.pm2/logs/vllm-lb-out.log")}
TEMP_PORTS = {"ollama": 8016, "vllm": 8015}

ap = argparse.ArgumentParser()
ap.add_argument("--backend", choices=["ollama", "vllm", "both"], default="both")
ap.add_argument("--vllm-url", default=None)
ap.add_argument("--load", action="store_true")
ap.add_argument("--temp-only", action="store_true")
args = ap.parse_args()

sys.path.insert(0, BACKEND_DIR)
from dotenv import dotenv_values
ENV = dotenv_values(f"{BACKEND_DIR}/.env")
VLLM_URL = (args.vllm_url or ENV.get("VLLM_BASE_URL") or "http://127.0.0.1:11501").rstrip("/")

results = []
_temp_procs = []


def check(name, ok, detail=""):
    results.append(ok)
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" — {detail}" if detail else ""))
    return ok


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True).stdout


def chat(base, prompt, user=TEST_USER, model="mistral:7b", stop_after=None, timeout=180):
    """Stream one chat. Returns dict(done, secs, steps, error, chunks, text)."""
    out = {"done": False, "steps": [], "error": None, "chunks": 0, "text": ""}
    t0 = time.time()
    try:
        r = requests.post(f"{base}/assistant/stream", headers={"X-User-Email": user},
                          json={"input": prompt, "use_case": "general", "model": model},
                          stream=True, timeout=timeout)
        for line in r.iter_lines(decode_unicode=True):
            if not line or not line.startswith("data: "):
                continue
            e = json.loads(line[6:])
            if "step" in e:
                out["steps"].append(e["step"])
            if "t" in e:
                out["chunks"] += 1
                out["text"] += e["t"]
                if stop_after and out["chunks"] >= stop_after:
                    r.close()
                    break
            if e.get("error"):
                out["error"] = e["error"]
                break
            if e.get("done"):
                out["done"] = True
                out["text"] = e.get("clean", out["text"])
                break
    except Exception as exc:
        out["error"] = f"{type(exc).__name__}: {exc}"
    out["secs"] = round(time.time() - t0, 1)
    return out


def clear_history(base, user=TEST_USER):
    try:
        requests.delete(f"{base}/sales/history?use_case=general", headers={"X-User-Email": user}, timeout=10)
    except Exception:
        pass


def backend_of(base):
    """Which LLM backend a running Apex instance uses (pre-2026-10-07 code = ollama)."""
    try:
        return requests.get(f"{base}/assistant/models", timeout=10).json().get("backend", "ollama")
    except Exception:
        return None


def start_temp_instance(backend):
    """Start the current backend code on a spare localhost port with LLM_BACKEND overridden."""
    port = TEMP_PORTS[backend]
    env = dict(os.environ, LLM_BACKEND=backend, DIGEST_RECIPIENTS="", PYTHONDONTWRITEBYTECODE="1")
    if backend == "vllm":
        env["VLLM_BASE_URL"] = VLLM_URL
    log = open(f"/tmp/apex_verify_{backend}_{port}.log", "w")
    p = subprocess.Popen([PY, "-c", f"from app import create_app; create_app().run(host='127.0.0.1', port={port}, threaded=True)"],
                         cwd=BACKEND_DIR, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    _temp_procs.append(p)
    base = f"http://127.0.0.1:{port}"
    for _ in range(90):
        if p.poll() is not None:
            break
        try:
            if requests.get(f"{base}/health", timeout=2).status_code in (200, 503):
                return base
        except Exception:
            pass
        time.sleep(1)
    print(f"     temp instance failed to start — see {log.name}")
    return None


@atexit.register
def _stop_temp_instances():
    for p in _temp_procs:
        try:
            os.killpg(p.pid, signal.SIGTERM)
            p.wait(timeout=10)
        except Exception:
            pass


def make_invoice_pdf():
    """Small text PDF invoice with a random invoice no. (so the extraction cache never hits)."""
    import fitz
    inv = f"INV-{random.randint(100000, 999999)}"
    doc = fitz.open()
    page = doc.new_page()
    lines = [
        "ACME Components Pvt Ltd", "TAX INVOICE", f"Invoice No: {inv}", "Invoice Date: 05-10-2026",
        "PO No: PO-7781", "", "Sr  Item Code   Description             Qty  Unit Price  Amount  COO",
        "1   AC-100      USB-C Cable 1m          10   150.00      1500.00 CN",
        "2   AC-200      Wireless Mouse          5    600.00      3000.00 IN",
        "3   AC-300      Laptop Stand            2    1250.00     2500.00 CN",
        "", "Total: 7000.00",
    ]
    for i, l in enumerate(lines):
        page.insert_text((40, 60 + i * 18), l, fontsize=10, fontname="cour")
    return inv, doc.tobytes()


def llm_checks(backend, base, where):
    print(f"\n━━ Model checks on {backend.upper()} ({where}: {base}) ━━")

    print("\n  a. Model list")
    try:
        data = requests.get(f"{base}/assistant/models", timeout=15).json()
        models = {m["id"]: m for m in data.get("models", [])}
        check("/assistant/models lists qwen3-coder:30b as loaded", models.get("qwen3-coder:30b", {}).get("loaded") is True,
              ", ".join(f"{k}{'(loaded)' if v.get('loaded') else ''}{'→' + v['alias_of'] if v.get('alias_of') else ''}" for k, v in models.items()))
        if backend == "vllm":
            check("Apex Flash (mistral:7b) shown, aliased to qwen3-coder", models.get("mistral:7b", {}).get("alias_of") == "qwen3-coder:30b")
    except Exception as exc:
        check("/assistant/models answers", False, str(exc)[:100])

    print("\n  b. Chat finishes on its own (no Stop needed)")
    r = chat(base, "Give 3 tips for warehouse safety. Keep it short.")
    check("answer completes with 'done'", r["done"] and r["secs"] < 60, f"{r['secs']}s, error={r['error']}")
    if backend == "vllm":
        check("Apex Flash (mistral:7b) request answered by qwen3-coder on vLLM", r["done"] and bool(r["text"].strip()),
              (r["text"][:60] + "…") if r["text"] else r["error"])
        r = chat(base, "hello", model="auto")
        check("'auto' model answered on vLLM", r["done"], f"{r['secs']}s, error={r['error']}")

    print("\n  c. Stop actually stops the model")
    lb_log = LB_LOGS[backend]
    if os.path.exists(lb_log):
        mark = len(open(lb_log, errors="replace").read().splitlines())
        r = chat(base, "Write a 3000 word essay on logistics in India.", stop_after=20)
        time.sleep(6)
        new = open(lb_log, errors="replace").read().splitlines()[mark:]
        check("generation cancelled upstream after Stop", any("client disconnected" in l for l in new),
              f"stopped client at {r['secs']}s ({os.path.basename(lb_log)})")
    elif backend == "vllm":
        r = chat(base, "Write a 3000 word essay on logistics in India.", stop_after=20)
        time.sleep(6)
        try:
            m = re.search(r"^vllm:num_requests_running\{?[^}\n]*\}?\s+([\d.]+)", requests.get(f"{VLLM_URL}/metrics", timeout=5).text, re.M)
            running = float(m.group(1)) if m else None
            check("vLLM has no request still running after Stop", running == 0,
                  f"num_requests_running={running} (no vllm-lb log; read {VLLM_URL}/metrics — other users' requests also count)")
        except Exception as exc:
            check("vLLM has no request still running after Stop", False, str(exc)[:100])
    else:
        check("generation cancelled upstream after Stop", False, f"{lb_log} not found")

    print("\n  d. One-at-a-time per user (#5)")
    first = {}
    t = threading.Thread(target=lambda: first.update(chat(base, "Write a detailed 1200 word essay on supply chains.")))
    t.start(); time.sleep(3)
    r = chat(base, "Hi, quick question: what is GST?")
    waited = any("previous response" in s for s in r["steps"])
    outcome = "ran after the 1st finished" if r["done"] else (r["error"] or "neither done nor error")[:80]
    check("2nd request from same user waits for the 1st", waited and (r["done"] or "already have a response" in (r["error"] or "")),
          outcome if waited else "did not wait — limit not active")
    t.join()

    if args.load:
        print("\n  e. Queue under load (10 different users at once)")
        outs = [None] * 10
        def run(i):
            outs[i] = chat(base, "Write about 250 words on inventory planning.", user=f"apex-loadtest{i}@rptechindia.com")
        ths = [threading.Thread(target=run, args=(i,)) for i in range(10)]
        for th in ths: th.start(); time.sleep(0.2)
        for th in ths: th.join()
        queued = [o for o in outs if any("in line" in s for s in o["steps"])]
        check("all 10 finished", all(o["done"] for o in outs), f"{sum(o['done'] for o in outs)}/10 done, slowest {max(o['secs'] for o in outs)}s")
        check("extra users saw their queue position (only if > APEX_MAX_ACTIVE_GENERATIONS)", len(queued) >= 1 or backend == "vllm",
              f"{len(queued)} saw 'you're #N in line'")
        for i in range(10):
            clear_history(base, f"apex-loadtest{i}@rptechindia.com")

    print("\n  f. PDF extraction returns valid structured data")
    inv, pdf = make_invoice_pdf()
    try:
        res = requests.post(f"{base}/pdf-extractor/extract", files={"pdf": ("verify_invoice.pdf", pdf, "application/pdf")}, timeout=600)
        body = res.json()
        rows = body.get("rows", [])
        codes = sorted(str(x.get("model_item_no", "")) for x in rows)
        check("/pdf-extractor/extract: 3 line items, correct codes + invoice no", res.status_code == 200 and len(rows) == 3
              and codes == ["AC-100", "AC-200", "AC-300"] and all(inv in str(x.get("invoice_no", "")) for x in rows),
              f"HTTP {res.status_code}, {len(rows)} rows, codes={codes}, vendor={body.get('vendor_name')!r}, error={body.get('error')}")
    except Exception as exc:
        check("/pdf-extractor/extract", False, str(exc)[:120])
    try:
        res = requests.post(f"{base}/pdf-extractor/parse-nl-fields", json={"text": "vendor name, invoice total and every product with qty"}, timeout=300)
        body = res.json()
        check("/pdf-extractor/parse-nl-fields returns field definitions", res.status_code == 200 and isinstance(body.get("doc_fields"), list)
              and all({"key", "label", "type"} <= set(f) for f in body.get("doc_fields", []) + body.get("row_fields", [])),
              f"HTTP {res.status_code}, {len(body.get('doc_fields') or [])} doc + {len(body.get('row_fields') or [])} row fields, error={body.get('error')}")
    except Exception as exc:
        check("/pdf-extractor/parse-nl-fields", False, str(exc)[:120])

    if backend == "vllm":
        print("\n  g. vLLM JSON output (response_format json_schema) — straight to the vLLM server")
        from services.pdf_extractor.ai_client import STD_SCHEMA
        ok_runs, details = 0, []
        for i in range(3):
            try:
                res = requests.post(f"{VLLM_URL}/v1/chat/completions", timeout=300, json={
                    "model": "qwen3-coder:30b", "temperature": 0.7, "max_tokens": 2048,
                    "messages": [{"role": "user", "content": "Extract the line items as JSON.\nVendor: Foo Traders\n"
                                  "1 X-1 Bolt 4 pcs @ 10 = 40\n2 X-2 Nut 10 pcs @ 2 = 20"}],
                    "response_format": {"type": "json_schema", "json_schema": {"name": "line_items", "schema": STD_SCHEMA, "strict": True}}})
                content = res.json()["choices"][0]["message"]["content"]
                data = json.loads(content)
                good = set(data) == {"vendor_name", "line_items"} and isinstance(data["line_items"], list) and all(
                    isinstance(x, dict) and set(x) == set(STD_SCHEMA["properties"]["line_items"]["items"]["properties"]) for x in data["line_items"])
                ok_runs += good
                details.append(f"{len(data['line_items'])} items" if good else "schema mismatch")
            except Exception as exc:
                details.append(f"{type(exc).__name__}: {str(exc)[:60]}")
        check("3/3 replies parse as JSON and match the schema exactly (temperature 0.7)", ok_runs == 3, "; ".join(details))

    clear_history(base)


# ── 1. infrastructure (backend-independent) ──────────────────────────────────
print("\n1. Services & ports (#8)")
ports = sh("ss -ltn")
watch = [("8005", "127.0.0.1"), ("11434", "127.0.0.1"), ("11500", "127.0.0.1")]
if re.search(r":11501\s", ports):
    watch.append(("11501", "127.0.0.1"))
for port, want in watch:
    addrs = re.findall(rf"(\S+):{port}\s", ports)
    check(f"port {port} localhost-only", bool(addrs) and all(a in (want, "[::1]") for a in addrs), ", ".join(addrs) or "not listening")
lan = sh("ip -4 -br addr show enP7s7").split()
lan_ip = lan[2].split("/")[0] if len(lan) > 2 else "192.168.10.54"
for port, _ in watch:
    try:
        requests.get(f"http://{lan_ip}:{port}/", timeout=3)
        check(f"port {port} refused from LAN IP {lan_ip}", False, "still reachable")
    except requests.exceptions.ConnectionError:
        check(f"port {port} refused from LAN IP {lan_ip}", True)

print("\n2. Backend workers (#3)")
master = sh("pgrep -af 'gunicorn.*create_app' | head -1")
check("gunicorn uses gthread with 16 threads", "gthread" in master and "--threads 16" in master, master.strip()[:120])

print("\n3. Memory (#6)")
kv = sh("journalctl -u ollama --since '-3h' --no-pager | grep 'llama_kv_cache: size' | tail -3")
check("Ollama KV cache is q8_0", "q8_0" in kv, (re.findall(r"K \((\w+)\)", kv) or ["no model loaded since restart"])[-1])
print("     " + sh("ollama ps").replace("\n", "\n     ").rstrip())
avail = int(sh("free -g | awk '/Mem:/{print $7}'").strip() or 0)
check("free RAM >= 10 GB", avail >= 10, f"{avail} GB available")

# ── 2. model checks, once per backend ────────────────────────────────────────
prod_backend = backend_of(PROD)
print(f"\nProduction backend (127.0.0.1:8005) is running LLM_BACKEND={prod_backend}; vLLM under test: {VLLM_URL}")
for backend in (["ollama", "vllm"] if args.backend == "both" else [args.backend]):
    if backend == "vllm":
        try:
            requests.get(f"{VLLM_URL}/v1/models", timeout=5).raise_for_status()
        except Exception as exc:
            check(f"vLLM reachable at {VLLM_URL}", False, f"{type(exc).__name__} — pass --vllm-url or set VLLM_BASE_URL")
            continue
    if prod_backend == backend and not args.temp_only:
        llm_checks(backend, PROD, "production")
    else:
        base = start_temp_instance(backend)
        if not check(f"temporary {backend} instance started on :{TEMP_PORTS[backend]}", base is not None):
            continue
        llm_checks(backend, base, "temporary instance")

# ── 3. the rest of the app ──────────────────────────────────────────────────
print("\n8. Login profile endpoint (#11)")
r = requests.post(f"{PROD}/auth/employee-profile", json={"email": TEST_USER}, timeout=30)
check("no more 500 (JSON answer)", r.status_code != 500 and r.headers.get("content-type", "").startswith("application/json"), f"HTTP {r.status_code} {r.text[:80]}")

print("\n9. Frontend")
for path in ("/", "/dashboard", "/forgot-password"):
    check(f"GET {path}", requests.get(FRONTEND + path, timeout=15).status_code == 200)
r = requests.get(f"{FRONTEND}/auth/set-password/verify-test-token", timeout=15)
check("auth pages reach backend via same-origin /auth", r.ok and "valid" in r.text, r.text[:60])

clear_history(PROD)
print(f"\n{sum(results)}/{len(results)} checks passed")
sys.exit(0 if all(results) else 1)
