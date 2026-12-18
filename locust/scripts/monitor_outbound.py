#!/usr/bin/env python3
"""Load-machine 5-second telemetry collector (CPU, RAM, Locust FDs, TCP sockets)."""

import argparse
import csv
from datetime import datetime, timezone
import os
import resource
import signal
import time
from pathlib import Path

import psutil

FIELDS = [
    "utc", "cpu_pct", "cpu_max_core_pct", "locust_cpu_pct",
    "mem_pct", "open_fds", "fd_limit", "tcp_sockets",
]


def _is_locust_process(pid: int, name: str | None, cmdline: list[str] | None) -> bool:
    if pid == os.getpid():
        return False
    if (name or "").lower() == "locust":
        return True
    if not cmdline:
        return False
    exe = Path(cmdline[0]).name.lower()
    if exe == "locust":
        return True
    if exe.startswith("python"):
        if len(cmdline) >= 2 and Path(cmdline[1]).name.lower() == "locust":
            return True
        if len(cmdline) >= 3 and cmdline[1] == "-m" and cmdline[2] == "locust":
            return True
    return False


def _prime_new_locust_procs(seen_procs: dict[int, psutil.Process]) -> set[int]:
    active_pids: set[int] = set()
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = proc.info["pid"]
            if not _is_locust_process(pid, proc.info.get("name"), proc.info.get("cmdline")):
                continue
            active_pids.add(pid)
            if pid not in seen_procs:
                proc.cpu_percent(interval=None)
                seen_procs[pid] = proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return active_pids


def _locust_stats(seen_procs: dict[int, psutil.Process]) -> tuple[float, int]:
    active_pids = _prime_new_locust_procs(seen_procs)
    for pid in list(seen_procs):
        if pid not in active_pids:
            seen_procs.pop(pid, None)

    total_cpu = 0.0
    total_fds = 0
    for pid, proc in list(seen_procs.items()):
        try:
            total_cpu += proc.cpu_percent(interval=None)
            total_fds += proc.num_fds()
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            seen_procs.pop(pid, None)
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
    seen_procs: dict[int, psutil.Process] = {}
    psutil.cpu_percent(interval=None, percpu=True)
    _prime_new_locust_procs(seen_procs)

    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()
        f.flush()

        while not stop:
            # Sleep in small chunks so SIGTERM/SIGINT exits promptly,
            # and prime any newly spawned Locust processes ~once per second.
            now = time.monotonic()
            deadline = now + args.interval
            next_prime = now + 1.0
            while not stop and time.monotonic() < deadline:
                now = time.monotonic()
                if now >= next_prime:
                    _prime_new_locust_procs(seen_procs)
                    next_prime = now + 1.0
                time.sleep(min(0.2, max(0.0, deadline - now)))
            if stop:
                break

            per_core = psutil.cpu_percent(interval=None, percpu=True)
            cpu_avg = round(sum(per_core) / len(per_core), 1) if per_core else 0.0
            cpu_max = round(max(per_core), 1) if per_core else 0.0
            locust_cpu, open_fds = _locust_stats(seen_procs)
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
