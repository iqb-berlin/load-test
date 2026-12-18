# Agent Guidelines (`locust/`)

## Environment Assumptions
- **OS:** Always assume **Linux** on both the load-generator machine and the target server. Linux-native interfaces (`/proc`, `ss`, `bash`, `ulimit`, `psutil` FD counts) are expected; do not add macOS/Windows compatibility branches.
- **Target host:** Runs Linux + Docker Compose. Keep shell/`awk` scripts compatible with both `mawk` (Debian/Ubuntu default, 32-bit `%d` printf) and `gawk`, and avoid assuming SFTP is enabled for `scp` (fallback to `scp -O`).
- **Portability:** Keep scripts portable across any Linux load/target pair—never hardcode hostnames, NIC names, usernames, or compose paths.

## Safety & Verification
- **Secrets:** Never print, log, pass on process argv, or commit values from `config/target.env`, `.env`, `.env.prod`, or `REDIS_PASSWORD`.
- **Tests:** Run `./.venv/bin/pytest -v tests/` from `locust/` after changes.
