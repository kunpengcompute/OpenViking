# SPDX-License-Identifier: AGPL-3.0

"""Verify inherited service affinity against the selected node and save evidence."""

import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path

from resolve_numa import parse_list, proc_status


def main():
    run = Path(os.environ["RUN_ROOT"])
    pid = int(sys.argv[1])
    selected = os.environ["OV_NUMA_NODE"]
    node = None if selected == "none" else int(selected)
    expected = set(os.sched_getaffinity(0))
    errors = []
    node_cpus = set()
    if node is not None:
        node_cpus = parse_list(Path(f"/sys/devices/system/node/node{node}/cpulist").read_text())
        if not expected or not expected <= node_cpus:
            errors.append("Runner CPU affinity is outside the selected NUMA node")

    threads = {}
    for task in Path(f"/proc/{pid}/task").iterdir():
        try:
            cpus = sorted(os.sched_getaffinity(int(task.name)))
        except ProcessLookupError:
            continue
        threads[task.name] = cpus
        if set(cpus) != expected:
            errors.append(f"Service thread {task.name} does not inherit runner CPU affinity")
    if not threads:
        errors.append("No live service threads were captured")

    cores = Counter()
    for cpu in sorted(expected):
        topology = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology")
        package = (topology / "physical_package_id").read_text().strip()
        core = (topology / "core_id").read_text().strip()
        cores[f"{package}:{core}"] += 1
    maps = Path(f"/proc/{pid}/numa_maps").read_text()
    service_status = proc_status(pid)
    policy = ""
    policy_stderr = ""
    if shutil.which("numactl"):
        result = subprocess.run(["numactl", "--show"], text=True, capture_output=True, check=True)
        policy, policy_stderr = result.stdout, result.stderr
    if node is not None:
        show = dict(line.split(":", 1) for line in policy.splitlines() if ":" in line)
        if show.get("policy", "").strip() != "bind" or show.get("membind", "").split() != [
            str(node)
        ]:
            errors.append("Runner memory policy is not bound to the selected NUMA node")
        policies = [line.split()[1] for line in maps.splitlines() if len(line.split()) > 1]
        if f"bind:{node}" not in policies:
            errors.append("Service numa_maps has no mapping with the selected bind policy")
        if any(value.startswith("bind:") and value != f"bind:{node}" for value in policies):
            errors.append("Service numa_maps contains a different bind policy")
        if node not in parse_list(service_status["Mems_allowed_list"]):
            errors.append("Selected node is outside service allowed memory nodes")
    pages = Counter()
    for memory_node, count in re.findall(r"\bN(\d+)=(\d+)", maps):
        pages[memory_node] += int(count)
    sampled_at = datetime.now().astimezone().isoformat()
    smt = any(count > 1 for count in cores.values())
    cpu_list = ",".join(map(str, sorted(expected)))
    record = {
        "validated": not errors,
        "errors": errors,
        "sampled_at": sampled_at,
        "pid": pid,
        "numa_node": node,
        "runner_cpus": sorted(expected),
        "node_cpus": sorted(node_cpus),
        "threads": threads,
        "logical_cpu_count": len(expected),
        "physical_core_count": len(cores),
        "selected_threads_per_core": dict(cores),
        "smt_threads_selected": smt,
        "numactl_show": policy,
        "numactl_stderr": policy_stderr,
        "proc_status": service_status,
        "numa_maps": maps,
        "resident_pages_by_node": dict(pages),
        "report_fields": {
            "测试方式": "单 NUMA CPU 与内存绑定"
            if node is not None
            else "继承启动环境 CPU 与内存策略",
            "NUMA 节点": str(node) if node is not None else "none",
            "CPU 范围": cpu_list,
            "物理核 / 逻辑 CPU": f"{len(cores)} / {len(expected)}",
            "SMT 使用": "选中同一物理核的多个线程" if smt else "每个选中物理核一个线程",
            "服务线程验证": f"{len(threads)} 个存活线程与启动进程亲和性一致"
            if not errors
            else "; ".join(errors),
            "内存策略验证": f"启动进程 bind:{node}；服务 numa_maps bind:{node}"
            if node is not None
            else policy.strip(),
            "作用范围": "OpenViking 服务及测试流水线子进程继承绑定",
            "核独占": "共享主机 CPU 亲和性约束",
            "采样时间": sampled_at,
        },
        "notes": "驻留页包含共享映射；resident_pages_by_node 与进程分配策略分别记录。",
    }
    output = run / "metrics" / "affinity.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    if errors:
        raise SystemExit("; ".join(errors))
    print(
        f"Affinity verified: PID {pid}, {len(cores)} physical cores / {len(expected)} logical CPUs"
    )


if __name__ == "__main__":
    main()
