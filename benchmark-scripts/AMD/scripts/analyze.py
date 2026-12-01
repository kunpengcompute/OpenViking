#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0

"""OpenViking 写入/检索时延分析器（剔除模型调度 + 流式窗口等待）。

用法:
  python3 analyze.py --run-root <RUN_ROOT> --version <vX> --out <报告目录>

口径（在报告计算环节做，不改代码）:
  写入 local = summary.duration_ms
              − max(archive_summary 分支模型耗时, long_term 分支模型耗时 + window_wait)
  检索 local = summary.duration_ms − embed_query
  检索 5 项 = 查询准备 / 向量召回 / 结果处理 / 正文读取（AGFS） / 正文读取（服务处理）
  其中「模型耗时」= 所有 *.llm_call 与 embedding 阶段；两条抽取分支并行，故取 max。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import statistics
from pathlib import Path

WIN_SUFFIX = ".window_wait"


def _dm(stages: dict, key: str) -> float:
    v = stages.get(key)
    if isinstance(v, dict):
        return float(v.get("duration_ms", 0) or 0)
    return 0.0


def _is_model_stage(name: str) -> bool:
    return name.endswith(".llm_call") or "embedding" in name or "embed_query" in name


def _union_ms(intervals: list[tuple[int, int]]) -> float:
    """区间并集（ns → ms），避免嵌套/并行 AGFS 调用重复计时。"""
    total, cur_s, cur_e = 0.0, None, None
    for s, e in sorted(intervals):
        if cur_s is None:
            cur_s, cur_e = s, e
        elif s <= cur_e:
            cur_e = max(cur_e, e)
        else:
            total += (cur_e - cur_s) / 1e6
            cur_s, cur_e = s, e
    if cur_s is not None:
        total += (cur_e - cur_s) / 1e6
    return total


def _agfs_read_metrics(run_root: Path) -> dict | None:
    """正文读取两项：AGFS 区间并集 / 服务端墙钟扣除 AGFS 后的服务处理。"""
    path = None
    for name in ("agfs_spans.jsonl", "metrics/agfs_spans.jsonl", "raw_metrics/agfs_spans.jsonl"):
        if (run_root / name).exists():
            path = run_root / name
            break
    if path is None:
        return None
    http_read: dict[str, float] = {}
    agfs_iv: dict[str, list[tuple[int, int]]] = {}
    with path.open(encoding="utf-8") as f:
        for line in f:
            try:
                d = json.loads(line)
            except json.JSONDecodeError:
                continue
            if d.get("kind") == "http":
                if d.get("route") == "content.read":
                    http_read[d.get("request_id")] = float(d.get("wall_ms") or 0.0)
            elif d.get("request_id"):
                start_ns, end_ns = d.get("start_ns"), d.get("end_ns")
                if start_ns is None or end_ns is None:
                    # 缺字段的记录不能按 (0,0) 计入，否则会污染区间并集与服务耗时。
                    continue
                agfs_iv.setdefault(d["request_id"], []).append((start_ns, end_ns))
    agfs_sum = sum(_union_ms(agfs_iv[r]) for r in http_read if r in agfs_iv)
    service_sum = sum(
        max(http_read[r] - _union_ms(agfs_iv[r]), 0.0) if r in agfs_iv else http_read[r]
        for r in http_read
    )
    return {"n_reads": len(http_read), "agfs_sum_ms": agfs_sum, "service_sum_ms": service_sum}


def _pct(xs: list[float], q: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    pos = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] if lo == hi else xs[lo] * (hi - pos) + xs[hi] * (pos - lo)


def _stats(xs: list[float]) -> dict:
    return {
        "n": len(xs),
        "avg": statistics.fmean(xs) if xs else 0.0,
        "p50": _pct(xs, 50),
        "p95": _pct(xs, 95),
        "min": min(xs) if xs else 0.0,
        "max": max(xs) if xs else 0.0,
    }


# 本地写入时间「7 组累加口径」：与《OpenViking-写入检索各阶段计算口径.md》§2.1 一致。
# 只取叶子阶段，父阶段（branch.* / parallel_extraction / extract_loop /
# streaming_update / merge_wait_apply）不计，避免与子阶段重复；
# long_term.persist.* 已包含在 apply_detail.persist 内，故不再单列。
# 持久化与向量写入（与流式追加重叠、含异步入队）不单列，其时间并入
# 「关系与提交」的提交残差；并行收尾亦不单列。
LOCAL_SUM_GROUPS: dict[str, list[str]] = {
    "提交准备": ["context_prepare"],
    "归档摘要(本地)": ["archive_summary.input_prepare", "archive_summary.persist"],
    "长期记忆准备": ["long_term.default_files", "long_term.context_prepare"],
    "记忆抽取(本地)": [
        "extract.long_term.prompt_schema",
        "extract.long_term.json_parse",
        "extract.long_term.resolve_operations",
        "extract.long_term.existing_check",
        "extract.long_term.patch_validate",
        "extract.long_term.finalize",
    ],
    "流式合并(本地)": [
        "long_term.streaming.route",
        "long_term.streaming.patch_merge",
    ],
    "长期记忆收尾": ["long_term.memory_diff", "long_term.memory_diff_build"],
}


def local_sum_metrics(s: dict) -> dict:
    """返回写入 7 组本地耗时（ms），最后一组为提交残差。"""
    st = s.get("write", {}).get("stages", {})
    total = float(s.get("duration_ms", 0) or 0)
    out = {g: sum(_dm(st, k) for k in ks) for g, ks in LOCAL_SUM_GROUPS.items()}
    # 关系与提交 = 活跃计数更新 + 提交残差（扣掉提交准备、并行分支、索引队列等待）
    commit_tail = max(
        total
        - _dm(st, "context_prepare")
        - _dm(st, "parallel_extraction")
        - _dm(st, "queue_drain"),
        0.0,
    )
    out["关系与提交"] = _dm(st, "active_count_update") + commit_tail
    return out


# 本地检索时间「累加口径」：查询准备 / 向量召回 / 结果处理（服务端打点）。
# 另两项正文读取（AGFS / 服务处理）来自 AGFS spans，聚合后在 analyze() 中补齐。
# 排除 Query Embedding（embed_query，模型调用）。
SEARCH_LOCAL_GROUPS: dict[str, list[str]] = {
    "查询准备": ["request_prepare", "collection_check"],
    "向量召回": ["vector_retrieval"],
    "结果处理": ["result_processing"],
}


def search_local_metrics(rec: dict) -> dict:
    """返回检索 3 个服务端打点阶段的本地耗时（ms）。"""
    sm = rec.get("telemetry", {}).get("summary", {})
    st = sm.get("search", {})
    return {g: sum(_dm(st, k) for k in ks) for g, ks in SEARCH_LOCAL_GROUPS.items()}


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------
def load_write_commits(run_root: Path) -> list[dict]:
    csvp = run_root / "metrics" / "import_success.csv"
    out: list[dict] = []
    if not csvp.exists():
        return out
    with csvp.open(encoding="utf-8-sig", newline="") as h:
        for row in csv.DictReader(h):
            for item in json.loads(row.get("telemetry_json") or "[]"):
                s = item.get("summary", {})
                if s:
                    out.append(s)
    return out


def write_metrics(s: dict) -> dict:
    st = s.get("write", {}).get("stages", {})
    total = float(s.get("duration_ms", 0) or 0)
    arch = sum(_dm(st, k) for k in st if k.startswith("archive_summary.") and _is_model_stage(k))
    lt_extract = sum(
        _dm(st, k) for k in st if k.startswith("extract.long_term.") and _is_model_stage(k)
    )
    # 流式合并的 LLM 会被 split 到多个 merge group，逐组累加的 merge_detail.llm_call 会超过
    # 挂钟（多 group overcount）；而 critical group 的 batch_execute 正是合并阶段的挂钟
    # （≈ long_term.streaming_update − window_wait），故取二者较小值作为流式合并模型时间。
    # 未标记 merge_detail.llm_call 的旧版本该项为 0，口径完全不变。
    merge_llm = _dm(st, "long_term.streaming.merge_detail.llm_call")
    merge_wall = _dm(st, "long_term.streaming.merge_detail.batch_execute")
    lt = lt_extract + (min(merge_llm, merge_wall) if merge_llm > 0 else 0.0)
    wait = sum(_dm(st, k) for k in st if k.endswith(WIN_SUFFIX))
    outside = sum(
        _dm(st, k)
        for k in st
        if _is_model_stage(k)
        and not k.startswith("archive_summary.")
        and not k.startswith("extract.long_term.")
        and not k.startswith("long_term.streaming.")
    )
    union = max(arch, lt + wait)
    local = total - union
    prefetch = _dm(st, "extract.long_term.prefetch")
    # 本地净值：local 再扣除上下文预取
    local_net = local - prefetch
    # 本地累加口径：逐项相加各本地阶段（排除模型/预取/窗口等待）
    local_sum = sum(local_sum_metrics(s).values())
    return {
        "total": total,
        "arch_model": arch,
        "lt_model": lt,
        "window_wait": wait,
        "outside_model": outside,
        "union": union,
        "local": local,
        "prefetch": prefetch,
        "local_net": local_net,
        "local_sum": local_sum,
    }


# ---------------------------------------------------------------------------
# 检索
# ---------------------------------------------------------------------------
def load_search_records(run_root: Path) -> list[dict]:
    p = run_root / "metrics" / "search_telemetry_raw.jsonl"
    if not p.exists():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


def search_metrics(rec: dict) -> dict:
    s = rec.get("telemetry", {}).get("summary", {})
    st = s.get("search", {})
    total = float(s.get("duration_ms", 0) or 0)
    embed = _dm(st, "embed_query")
    model = sum(_dm(st, k) for k in st if _is_model_stage(k))
    return {"total": total, "model": model, "embed_query": embed, "local": total - model}


# ---------------------------------------------------------------------------
def analyze(run_root: Path, version: str) -> dict:
    commits = load_write_commits(run_root)
    wrows = [write_metrics(s) for s in commits]
    lsw = [local_sum_metrics(s) for s in commits]
    recs = load_search_records(run_root)
    ok_recs = [r for r in recs if r.get("telemetry", {}).get("summary")]
    search_errors = len(recs) - len(ok_recs)
    srows = [search_metrics(r) for r in ok_recs]
    ssg = [search_local_metrics(r) for r in ok_recs]
    nq = len(ok_recs)
    ar = _agfs_read_metrics(run_root)
    sgrp = {g: _stats([v[g] for v in ssg]) for g in ssg[0]} if ssg else {}
    sgrp["正文读取（AGFS）"] = {"n": nq, "avg": ar["agfs_sum_ms"] / nq if ar and nq else 0.0}
    sgrp["正文读取（服务处理）"] = {"n": nq, "avg": ar["service_sum_ms"] / nq if ar and nq else 0.0}
    five_total = sum(s["avg"] for s in sgrp.values())

    # stage tables
    wstage: dict[str, list[float]] = {}
    for s in commits:
        for k, v in s.get("write", {}).get("stages", {}).items():
            if isinstance(v, dict):
                wstage.setdefault(k, []).append(float(v.get("duration_ms", 0) or 0))
    sstage: dict[str, list[float]] = {}
    for r in ok_recs:
        for k, v in r.get("telemetry", {}).get("summary", {}).get("search", {}).items():
            if isinstance(v, dict):
                sstage.setdefault(k, []).append(float(v.get("duration_ms", 0) or 0))

    return {
        "version": version,
        "run_root": str(run_root),
        "write_commits": len(commits),
        "search_rows": len(ok_recs),
        "search_errors": search_errors,
        "write": {
            "total": _stats([r["total"] for r in wrows]),
            "local": _stats([r["local"] for r in wrows]),
            "prefetch": _stats([r["prefetch"] for r in wrows]),
            "local_net": _stats([r["local_net"] for r in wrows]),
            "local_sum": _stats([r["local_sum"] for r in wrows]),
            "local_sum_groups": {g: _stats([v[g] for v in lsw]) for g in lsw[0]} if lsw else {},
            "union": _stats([r["union"] for r in wrows]),
            "window_wait": _stats([r["window_wait"] for r in wrows]),
            "arch_model": _stats([r["arch_model"] for r in wrows]),
            "lt_model": _stats([r["lt_model"] for r in wrows]),
            "outside_model": _stats([r["outside_model"] for r in wrows]),
            "negative_locals": sum(1 for r in wrows if r["local"] < 0),
        },
        "search": {
            "total": _stats([r["total"] for r in srows]),
            "local": _stats([r["local"] for r in srows]),
            "model": _stats([r["model"] for r in srows]),
            "embed_query": _stats([r["embed_query"] for r in srows]),
            "local_sum": {"n": nq, "avg": five_total},
            "local_sum_groups": sgrp,
            "five_total": five_total,
            "negative_locals": sum(1 for r in srows if r["local"] < 0),
        },
        "write_stages": {k: _stats(v) for k, v in sorted(wstage.items())},
        "search_stages": {k: _stats(v) for k, v in sorted(sstage.items())},
    }


# ---------------------------------------------------------------------------
def fmt(x: float, unit: str = "ms") -> str:
    if unit == "ms":
        return f"{x:,.3f}"
    return f"{x:,.2f}"


def stage_table(stages: dict, title: str) -> str:
    lines = [
        f"### {title}\n",
        "| 阶段 | n | 平均(ms) | p50 | p95 | min | max |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for k, s in stages.items():
        lines.append(
            f"| {k} | {s['n']} | {s['avg']:.3f} | {s['p50']:.3f} | {s['p95']:.3f} | {s['min']:.3f} | {s['max']:.3f} |"
        )
    return "\n".join(lines)


def comparison_table(cur: dict) -> str:
    rows = [
        ("写入总时延", cur["write"]["total"]["avg"]),
        ("写入本地净值(local−prefetch)", cur["write"]["local_net"]["avg"]),
        ("写入本地净值 p50", cur["write"]["local_net"]["p50"]),
        ("写入本地净值 p95", cur["write"]["local_net"]["p95"]),
        ("写入本地时间(累加口径)", cur["write"]["local_sum"]["avg"]),
        ("写入本地时间(累加) p50", cur["write"]["local_sum"]["p50"]),
        ("写入本地时间(累加) p95", cur["write"]["local_sum"]["p95"]),
        ("写入本地时延", cur["write"]["local"]["avg"]),
        ("写入本地 p50", cur["write"]["local"]["p50"]),
        ("写入本地 p95", cur["write"]["local"]["p95"]),
        ("上下文预取 prefetch", cur["write"]["prefetch"]["avg"]),
        ("写入窗口等待", cur["write"]["window_wait"]["avg"]),
        ("检索总时延", cur["search"]["total"]["avg"]),
        ("检索本地时延", cur["search"]["local"]["avg"]),
        ("检索本地时间(服务端 5 项)", cur["search"]["five_total"]),
    ]
    out = ["| 指标 | 本版本(ms) |", "|---|---:|"]
    for name, c in rows:
        out.append(f"| {name} | {c:,.3f} |" if c is not None else f"| {name} | - |")
    return "\n".join(out)


def build_markdown(cur: dict) -> str:
    env = {}
    envp = Path(cur["run_root"]) / "metrics" / "env_info.json"
    if envp.exists():
        env = json.loads(envp.read_text(encoding="utf-8"))
    L = []
    L.append(f"# OpenViking {cur['version']} 记忆写入/检索时延报告\n")
    L.append("## 1. 概要\n")
    L.append(f"- 版本：**{cur['version']}**")
    L.append(f"- 原始数据：`{cur['run_root']}`")
    L.append(f"- 提交(commit)数：{cur['write_commits']}；检索条数：{cur['search_rows']}")
    if cur.get("search_errors"):
        L.append(f"- 检索失败条数（瞬时错误，已排除）：{cur['search_errors']}")
    if env:
        L.append(
            f"- 环境：{env.get('cpu_model', '')} / {env.get('machine', '')} / "
            f"LLM={env.get('llm_model', '')} / Embedding={env.get('embedding_model', '')}"
        )
    L.append("")
    L.append("## 2. 本版本关键指标\n")
    L.append(comparison_table(cur))
    L.append("")
    L.append("## 3. 口径说明（剔除在报告计算环节完成）\n")
    L.append("```")
    L.append(
        "写入 local = summary.duration_ms - max(归档摘要分支模型耗时, 长期记忆分支模型耗时 + 窗口等待)"
    )
    L.append("写入 本地净值 = 写入 local - extract.long_term.prefetch")
    L.append("检索 local = summary.duration_ms - embed_query")
    L.append("检索 5 项 = 查询准备 + 向量召回 + 结果处理 + 正文读取(AGFS) + 正文读取(服务处理)")
    L.append("```")
    L.append(
        f"- 归档摘要分支模型耗时 avg={cur['write']['arch_model']['avg']:.3f}ms；"
        f"长期记忆分支模型耗时 avg={cur['write']['lt_model']['avg']:.3f}ms；"
        f"窗口等待 avg={cur['write']['window_wait']['avg']:.3f}ms"
    )
    L.append(
        f"- 上下文预取 prefetch avg={cur['write']['prefetch']['avg']:.3f}ms；"
        f"写入本地净值 avg={cur['write']['local_net']['avg']:.3f}ms"
        f"（p50 {cur['write']['local_net']['p50']:.3f} / p95 {cur['write']['local_net']['p95']:.3f}）"
    )
    L.append(
        f"- 写入 local 负值条数={cur['write']['negative_locals']}（应为 0）；"
        f"检索 local 负值条数={cur['search']['negative_locals']}（应为 0）"
    )
    L.append("")
    L.append("### 3.1 本地写入时间（7 组累加口径）\n")
    L.append(
        "7 组本地阶段逐项累加（排除模型调用/上下文预取/批次窗口等待），父阶段不计；"
        "持久化与向量写入、并行收尾不单列，落在「关系与提交」残差内：\n"
    )
    grp = cur["write"].get("local_sum_groups", {})
    L.append("| 分组 | avg(ms) | p50 | p95 |")
    L.append("|---|---:|---:|---:|")
    for g, s in grp.items():
        L.append(f"| {g} | {s['avg']:.3f} | {s['p50']:.3f} | {s['p95']:.3f} |")
    ls = cur["write"]["local_sum"]
    L.append(f"| **合计** | **{ls['avg']:.3f}** | **{ls['p50']:.3f}** | **{ls['p95']:.3f}** |")
    L.append("")
    L.append("### 3.2 本地检索时间（服务端 5 项）\n")
    L.append(
        "查询准备 + 向量召回 + 结果处理 + 正文读取(AGFS) + 正文读取(服务处理)；排除 Query Embedding：\n"
    )
    sgrp = cur["search"].get("local_sum_groups", {})
    L.append("| 阶段 | 本 run (ms/题) |")
    L.append("| --- | ---: |")
    for g, s in sgrp.items():
        L.append(f"| {g} | {s.get('avg', 0.0):.6f} |")
    L.append(f"| **5 项合计** | **{cur['search']['five_total']:.6f}** |")
    L.append("")
    L.append("## 4. 写入阶段明细\n")
    L.append(stage_table(cur["write_stages"], "write.stages（原始阶段，未剔除模型时间）"))
    L.append("")
    L.append("## 5. 检索阶段明细\n")
    L.append(stage_table(cur["search_stages"], "search stages"))
    L.append("")
    return "\n".join(L)


def write_csv(path: Path, stages: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as h:
        w = csv.writer(h)
        w.writerow(["stage", "n", "avg_ms", "p50_ms", "p95_ms", "min_ms", "max_ms"])
        for k, s in stages.items():
            w.writerow(
                [
                    k,
                    s["n"],
                    f"{s['avg']:.3f}",
                    f"{s['p50']:.3f}",
                    f"{s['p95']:.3f}",
                    f"{s['min']:.3f}",
                    f"{s['max']:.3f}",
                ]
            )


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--version", required=True)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    run_root = Path(a.run_root)
    cur = analyze(run_root, a.version)

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "latency.json").write_text(
        json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    write_csv(out / "write_stages.csv", cur["write_stages"])
    write_csv(out / "search_stages.csv", cur["search_stages"])
    md = build_markdown(cur)
    (out / f"OpenViking_{a.version}_时延报告.md").write_text(md, encoding="utf-8")
    print(
        f"[analyze] {a.version}: write local_net avg={cur['write']['local_net']['avg']:.2f}ms "
        f"(local {cur['write']['local']['avg']:.2f} - prefetch {cur['write']['prefetch']['avg']:.2f}) "
        f"p50={cur['write']['local_net']['p50']:.2f} p95={cur['write']['local_net']['p95']:.2f} "
        f"neg={cur['write']['negative_locals']} | write local_sum avg={cur['write']['local_sum']['avg']:.2f}ms "
        f"p50={cur['write']['local_sum']['p50']:.2f} p95={cur['write']['local_sum']['p95']:.2f} "
        f"| search local avg={cur['search']['local']['avg']:.2f}ms "
        f"neg={cur['search']['negative_locals']} | search 5items avg={cur['search']['five_total']:.2f}ms "
        f"| report -> {out}"
    )


if __name__ == "__main__":
    main()
