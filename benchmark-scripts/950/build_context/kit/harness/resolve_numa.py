# SPDX-License-Identifier: AGPL-3.0

"""Resolve a usable NUMA node from the current Linux CPU/memory allowance."""

import os
from pathlib import Path


def parse_list(value):
    values = set()
    for part in value.strip().split(","):
        if not part:
            continue
        bounds = part.split("-")
        first, last = int(bounds[0]), int(bounds[-1])
        values.update(range(first, last + 1))
    return values


def proc_status(pid="self"):
    return dict(
        line.split(":", 1)
        for line in Path(f"/proc/{pid}/status").read_text().splitlines()
        if ":" in line
    )


def usable_nodes():
    allowed_cpus = set(os.sched_getaffinity(0))
    allowed_mems = parse_list(proc_status()["Mems_allowed_list"])
    online = parse_list(Path("/sys/devices/system/cpu/online").read_text())
    nodes = {}
    for path in Path("/sys/devices/system/node").glob("node[0-9]*"):
        node = int(path.name[4:])
        cpus = parse_list((path / "cpulist").read_text()) & online & allowed_cpus
        if cpus and node in allowed_mems:
            nodes[node] = cpus
    return nodes


def resolve(requested, preferred, nodes):
    if requested == "none":
        return "none"
    if requested == "auto":
        if not nodes:
            raise ValueError("No NUMA node has both allowed CPUs and allowed memory")
        node = int(preferred) if preferred and int(preferred) in nodes else min(nodes)
    else:
        node = int(requested)
        if node not in nodes:
            raise ValueError(f"NUMA node {node} unavailable; usable nodes: {sorted(nodes)}")
    return str(node)


def main():
    requested = os.environ.get("OV_NUMA_NODE", "auto").strip().lower()
    preferred = os.environ.get("PACKAGE_DEFAULT_NUMA_NODE", "")
    print(resolve(requested, preferred, usable_nodes() if requested != "none" else {}))


if __name__ == "__main__":
    main()
