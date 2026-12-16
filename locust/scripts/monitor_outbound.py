#!/usr/bin/env python3
"""Load-machine 5-second telemetry collector (CPU, RAM, Locust FDs, TCP sockets)."""

import argparse
import csv
from datetime import datetime, timezone
import resource
import signal
import time
from pathlib import Path

import psutil

FIELDS = [
    "utc", "cpu_pct", "cpu_max_core_pct", "locust_cpu_pct",
    "mem_pct", "open_fds", "fd_limit", "tcp_sockets",
]


def _locust_stats() -> tuple[float, int]:
    total_cpu = 0.0
    total_fds = 0
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            cmd = " ".join(proc.info.get("cmdline") or []).lower()
            name = (proc.info.get("name") or "").lower()
            if "locust" not in name and "locust" not in cmd:
                continue
            total_cpu += proc.cpu_percent(interval=None)
            total_fds += proc.num_fds()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return round(total_cpu, 1), total_fds


def _tcp_socket_count() -> int:
    try:
        return len(psutil.net_connections(kind="tcp"))
    except (psutil.AccessDenied, OSError):
        return -1


def main() -> None:
    parser = argparse.ArgumentParser(description="Sample local load-generator metrics to CSV.")
    parser.add_argument("--out", required=True, help="Output CSV path")
    parser.add_argument("--interval", type=float, default=5.0, help="Sample interval in seconds (default: 5)")
    args = parser.parse_args()

    stop = False

    def _handle_signal(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd_limit = resource.getrlimit(resource.RLIMIT_NOFILE)[0]

    # Prime psutil CPU counters so the first sample isn't 0.0.
    psutil.cpu_percent(interval=None, percpu=True)
    _locust_stats()

    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        f.flush()

        while not stop:
            # Sleep in small chunks so SIGTERM/SIGINT exits promptly.
            deadline = time.monotonic() + args.interval
            while not stop and time.monotonic() < deadline:
                time.sleep(min(0.2, max(0.0, deadline - time.monotonic())))
            if stop:
                break

            per_core = psutil.cpu_percent(interval=None, percpu=True)
            cpu_avg = round(sum(per_core) / len(per_core), 1) if per_core else 0.0
            cpu_max = round(max(per_core), 1) if per_core else 0.0
            locust_cpu, open_fds = _locust_stats()
            mem_pct = round(psutil.virtual_memory().percent, 1)

            writer.writerow({
                "utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "cpu_pct": cpu_avg,
                "cpu_max_core_pct": cpu_max,
                "locust_cpu_pct": locust_cpu,
                "mem_pct": mem_pct,
                "open_fds": open_fds,
                "fd_limit": fd_limit,
                "tcp_sockets": _tcp_socket_count(),
            })
            f.flush()


if __name__ == "__main__":
    main()
