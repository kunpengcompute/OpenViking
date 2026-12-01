# SPDX-License-Identifier: AGPL-3.0

"""Record and validate the filesystem used by all measured run artifacts."""

import json
import os
import subprocess
from pathlib import Path

run = Path(os.environ["RUN_ROOT"]).resolve()
mount = json.loads(
    subprocess.check_output(
        ["findmnt", "-J", "-T", str(run), "-o", "TARGET,SOURCE,FSTYPE,OPTIONS"], text=True
    )
)["filesystems"][0]
disk = os.statvfs(run)
available = disk.f_bavail * disk.f_frsize
if os.environ.get("BENCH_RUN_BASE"):
    if not run.is_relative_to("/dev/shm") or mount["fstype"] != "tmpfs":
        raise SystemExit("BENCH_RUN_BASE requires a dedicated /dev/shm tmpfs directory")
    if available < 2 * 1024**3:
        raise SystemExit("tmpfs requires at least 2 GiB free")
    os.chmod(run.parent, 0o700)
info = {
    "run_root": str(run),
    "filesystem": mount,
    "available_bytes": available,
    "cpu_affinity": sorted(os.sched_getaffinity(0)),
    "meminfo": Path("/proc/meminfo").read_text(),
    "scope": "dataset, state, logs, metrics and reports; installed runtime remains on disk",
}
(run / "metrics/storage_environment.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
print("Run filesystem:", mount["fstype"])
