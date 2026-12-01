# SPDX-License-Identifier: AGPL-3.0

"""Aggregate AGFS call scopes without adding overlapping parent spans."""

import collections
import json
import os
import statistics
from pathlib import Path

from agfs_probe import union_ms


def main():
    root = Path(os.environ["RUN_ROOT"])
    source = root / "metrics/agfs_spans.jsonl"
    if not source.exists():
        return
    assert not (root / "metrics/agfs_timing_error.txt").exists()
    records = [json.loads(line) for line in source.read_text().splitlines()]
    groups = collections.defaultdict(list)
    requests = {r["request_id"]: r for r in records if r["kind"] == "http"}
    calls = [r for r in records if r["kind"] == "agfs"]
    for row in calls:
        workers = row["workers"]
        assert all(
            row["start_ns"] <= w["start_ns"] <= w["end_ns"] <= row["end_ns"] for w in workers
        )
        worker_ms = sum((w["end_ns"] - w["start_ns"]) / 1e6 for w in workers)
        other_ms = row["wall_ms"] - worker_ms
        assert other_ms >= -1e-6
        groups[(row.get("operation") or "background", row["method"])].append(
            {
                **row,
                "worker_ms": worker_ms,
                "handoff_ms": other_ms,
                "thread_cpu_ms": sum(w["thread_cpu_ms"] for w in workers),
            }
        )
    summary = []
    for (operation, method), rows in sorted(groups.items()):
        summary.append(
            {
                "operation": operation,
                "method": method,
                "count": len(rows),
                "success_count": sum(r["ok"] for r in rows),
                **{
                    k: statistics.mean(r[k] for r in rows)
                    for k in ["wall_ms", "worker_ms", "handoff_ms", "thread_cpu_ms"]
                },
            }
        )
    reads = []
    for rid, request in requests.items():
        if request["route"] != "content.read" or request["status"] != 200:
            continue
        spans = [r for r in calls if r["request_id"] == rid and r["end_ns"] <= request["end_ns"]]
        assert any(s["method"] == "read" for s in spans)
        agfs = union_ms(spans)
        assert agfs <= request["wall_ms"] + 1e-6
        reads.append(
            {
                "request_id": rid,
                "service_ms": request["wall_ms"],
                "agfs_ms": agfs,
                "service_other_ms": request["wall_ms"] - agfs,
            }
        )
    result = {
        "agfs_calls": summary,
        "read_requests": reads,
        "counts": {"agfs": len(calls), "reads": len(reads)},
    }
    (root / "metrics/agfs_summary.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    text = "# AGFS本地操作补充报告\n\n## AGFS调用\n\n"
    text += "| 所属操作 | AGFS方法 | 次数 | 平均耗时(ms) | 工作线程内(ms) | 线程交接与返回(ms) |\n|---|---|---:|---:|---:|---:|\n"
    for row in summary:
        text += f"| {row['operation']} | {row['method']} | {row['count']} | {row['wall_ms']:.6f} | {row['worker_ms']:.6f} | {row['handoff_ms']:.6f} |\n"
    text += "\n每行按AGFS方法调用统计；工作线程内包含原生调用与等待。写入流程中的read、stat、锁和write均保留。\n\n"
    if reads:
        text += "## 记忆正文读取（服务端本地操作）\n\n| 阶段 | 平均耗时(ms/请求) |\n|---|---:|\n"
        for key, label in [
            ("agfs_ms", "AGFS操作区间并集"),
            ("service_other_ms", "服务其他处理"),
            ("service_ms", "合计"),
        ]:
            text += f"| {label} | {statistics.mean(r[key] for r in reads):.6f} |\n"
        text += "\nAGFS按同请求的时间区间并集计算；服务端请求边界包含响应编码与发送交接。\n"
    (root / "reports/AGFS本地操作补充报告.md").write_text(text, encoding="utf-8")
    print(json.dumps(result["counts"]))


if __name__ == "__main__":
    main()
