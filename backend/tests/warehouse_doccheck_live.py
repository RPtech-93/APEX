"""Live end-to-end check of the Warehouse document check on STAGING code, WITHOUT restarting the server:
loads the staging app in this process and posts the PDFs to /assistant/stream-file (real route, agent
engine, model, read-only SAP) as a Warehouse test user. Needs REDIS_DB=14 (staging) in the environment.

    REDIS_DB=14 venv/bin/python tests/warehouse_doccheck_live.py <pdf> [<pdf> ...]
"""
import json
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
assert os.environ.get("REDIS_DB") == "14", "run with REDIS_DB=14 (staging Redis), never the production db"
import staging_wsgi  # noqa: E402

USER = "apex-test-plain@rptechindia.com"
USE_CASE = "agent:warehouse"


def ask(path, text=""):
    subprocess.run(["redis-cli", "-n", "14", "del", f"conv:{USER}:{USE_CASE}"], capture_output=True)
    c = staging_wsgi.app.test_client()
    with open(path, "rb") as f:
        r = c.post("/assistant/stream-file", data={"input": text, "use_case": USE_CASE,
                                                  "file": (f, os.path.basename(path))},
                   headers={"X-User-Email": USER}, content_type="multipart/form-data")
    steps, done = [], {}
    for line in r.get_data(as_text=True).split("\n"):
        if line.startswith("data: "):
            ev = json.loads(line[6:])
            if "step" in ev:
                steps.append(ev["step"])
            if ev.get("done"):
                done = ev
    return r.status_code, steps, done.get("clean", "")


if __name__ == "__main__":
    for p in sys.argv[1:]:
        code, steps, answer = ask(p)
        print("=" * 100, f"\nFILE: {os.path.basename(p)}  HTTP {code}\nSTEPS: {steps}\n\n{answer}\n", flush=True)
