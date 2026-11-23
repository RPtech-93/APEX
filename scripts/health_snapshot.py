#!/usr/bin/env python3
"""Daily health snapshot for Apex.

Appends one row to health_history.csv with:
    date, cpu_pct, ram_used_gib, ram_free_gib, swap_used_gib,
    gpu_util_pct, pm2_restarts, error_count

- ram_used_gib / ram_free_gib are based on MemAvailable (psutil's
  `available`), not raw `free`, since raw free is near-zero on a
  long-uptime box due to page cache and is not a useful signal.
- error_count is the number of new lines appended to
  backend/logs/apex_errors.log since the previous snapshot (tracked
  via a small state file, not a rolling time window).
- Runs under the system python3 (psutil 5.9.8 confirmed installed
  there) so it has no dependency on the backend venv.

Intended to run once a day via a systemd --user timer
(apex-health-snapshot.timer). Safe to re-run manually at any time;
each run appends exactly one row and advances the error-count
baseline.
"""
import csv
import json
import os
import shutil
import subprocess
from datetime import datetime

PROJECT_ROOT = "/home/admin/apex/apex-production"
CSV_PATH = os.path.join(PROJECT_ROOT, "health_history.csv")
ERROR_LOG_PATH = os.path.join(PROJECT_ROOT, "backend", "logs", "apex_errors.log")
STATE_PATH = os.path.join(PROJECT_ROOT, "scripts", ".health_snapshot_state.json")

CSV_HEADER = [
    "date",
    "cpu_pct",
    "ram_used_gib",
    "ram_free_gib",
    "swap_used_gib",
    "gpu_util_pct",
    "pm2_restarts",
    "error_count",
]

GIB = 1024 ** 3


def _find_bin(name, fallbacks):
    path = shutil.which(name)
    if path:
        return path
    for fb in fallbacks:
        if os.path.exists(fb):
            return fb
    return None


def get_cpu_ram_swap():
    import psutil

    cpu_pct = psutil.cpu_percent(interval=1)
    vm = psutil.virtual_memory()
    sm = psutil.swap_memory()
    ram_used_gib = round((vm.total - vm.available) / GIB, 2)
    ram_free_gib = round(vm.available / GIB, 2)
    swap_used_gib = round(sm.used / GIB, 2)
    return cpu_pct, ram_used_gib, ram_free_gib, swap_used_gib


def get_gpu_util():
    nvidia_smi = _find_bin("nvidia-smi", ["/usr/bin/nvidia-smi"])
    if not nvidia_smi:
        return None
    try:
        out = subprocess.run(
            [nvidia_smi, "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.strip()
        vals = [float(x.strip()) for x in out.splitlines() if x.strip()]
        if not vals:
            return None
        return round(sum(vals) / len(vals), 1)
    except Exception as exc:
        print(f"[health_snapshot] nvidia-smi query failed: {exc}")
        return None


def get_pm2_restarts():
    pm2 = _find_bin("pm2", ["/usr/bin/pm2", "/usr/local/bin/pm2"])
    if not pm2:
        return None
    try:
        out = subprocess.run(
            [pm2, "jlist"], capture_output=True, text=True, timeout=15, check=True,
        ).stdout
        procs = json.loads(out)
        return sum(p.get("pm2_env", {}).get("restart_time", 0) for p in procs)
    except Exception as exc:
        print(f"[health_snapshot] pm2 jlist query failed: {exc}")
        return None


def get_error_count():
    """New lines in apex_errors.log since the last snapshot."""
    try:
        with open(ERROR_LOG_PATH, "r", encoding="utf-8", errors="replace") as f:
            current_count = sum(1 for _ in f)
    except FileNotFoundError:
        current_count = 0

    last_count = 0
    if os.path.exists(STATE_PATH):
        try:
            with open(STATE_PATH, "r", encoding="utf-8") as f:
                last_count = json.load(f).get("last_line_count", 0)
        except Exception as exc:
            print(f"[health_snapshot] state read failed, resetting baseline: {exc}")
            last_count = 0

    if current_count >= last_count:
        new_errors = current_count - last_count
    else:
        # Log shrank (rotated/truncated) since last run — count everything
        # currently in the file rather than go negative.
        new_errors = current_count

    with open(STATE_PATH, "w", encoding="utf-8") as f:
        json.dump({"last_line_count": current_count}, f)

    return new_errors


def main():
    cpu_pct, ram_used_gib, ram_free_gib, swap_used_gib = get_cpu_ram_swap()
    gpu_util_pct = get_gpu_util()
    pm2_restarts = get_pm2_restarts()
    error_count = get_error_count()

    row = {
        "date": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "cpu_pct": cpu_pct,
        "ram_used_gib": ram_used_gib,
        "ram_free_gib": ram_free_gib,
        "swap_used_gib": swap_used_gib,
        "gpu_util_pct": gpu_util_pct,
        "pm2_restarts": pm2_restarts,
        "error_count": error_count,
    }

    write_header = not os.path.exists(CSV_PATH) or os.path.getsize(CSV_PATH) == 0
    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADER)
        if write_header:
            writer.writeheader()
        writer.writerow(row)

    print(f"[health_snapshot] appended row: {row}")


if __name__ == "__main__":
    main()
