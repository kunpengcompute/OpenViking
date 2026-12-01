#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0

"""OpenViking「本地写入检索各阶段报告」生成器。

口径：《OpenViking-写入检索各阶段计算口径.md》§2.1（写入 7 组）
  / 检索（服务端 5 项，需 AGFS 数据，缺失时不渲染该节）
  - 写入：任务内部耗时 summary.duration_ms；阶段值 stages[key].duration_ms，缺省记 0
  - 写入本地 7 组 = 提交准备 / 归档摘要(本地) / 长期记忆准备 / 记忆抽取(本地) /
    流式合并(本地) / 长期记忆收尾 / 关系与提交（含 queue_drain 扣除的提交残差）
  - 检索：HTTP 段 http_wall_ms（缺失回退 summary.duration_ms）
  - 检索 5 项 = 查询准备 / 向量召回 / 结果处理 / 正文读取（AGFS） / 正文读取（服务处理）
  - 统计：avg = fmean；p50/p95 线性插值分位；残差一律 max(·,0)
  - 聚合基数：写入按 commit 数、检索按题数
  - 参考行：写入 local 残差 = total − max(归档分支模型, 长期分支模型+window_wait)；
           local_net = local − prefetch

用法：
    python3 report_local_stages_ov.py --run-root <RUN> [--out 输出.md]

    run_root 需包含 metrics/import_success.csv 与 metrics/search_telemetry_raw.jsonl
    （原生 bisect 布局为 raw_metrics/ 下，容器 run 为 metrics/ 下，两者都支持）
"""

import argparse
import csv
import json
import statistics
from pathlib import Path

EXTRACT_KEYS = [
    "extract.long_term.prompt_schema",
    "extract.long_term.json_parse",
    "extract.long_term.resolve_operations",
    "extract.long_term.existing_check",
    "extract.long_term.patch_validate",
    "extract.long_term.finalize",
]
MODEL_HINTS = (".llm_call", "embedding", "embed_query")


def dm(stages, key):
    """阶段值：stages[key].duration_ms，非 dict 或缺省记 0。"""
    v = stages.get(key)
    return v.get("duration_ms", 0.0) if isinstance(v, dict) else 0.0


def is_model(name):
    return name.endswith(".llm_call") or "embedding" in name or "embed_query" in name


def quantile(xs, q):
    s = sorted(xs)
    pos = (len(s) - 1) * q / 100
    lo, hi = int(pos), min(int(pos) + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def stat(xs):
    return {
        "n": len(xs),
        "avg": statistics.fmean(xs) if xs else 0.0,
        "p50": quantile(xs, 50) if xs else 0.0,
        "p95": quantile(xs, 95) if xs else 0.0,
    }


def find_metrics(run_root):
    root = Path(run_root)
    for sub in ("metrics", "raw_metrics", ""):
        d = root / sub if sub else root
        w, s = d / "import_success.csv", d / "search_telemetry_raw.jsonl"
        if w.exists() and s.exists():
            return w, s
    raise SystemExit(f"!! 在 {run_root} 下找不到 import_success.csv / search_telemetry_raw.jsonl")


def load_write_commits(csv_path):
    commits = []
    with open(csv_path, encoding="utf-8-sig", newline="") as h:
        for row in csv.DictReader(h):
            for item in json.loads(row.get("telemetry_json") or "[]"):
                sm = item.get("summary", {})
                st = sm.get("write", {}).get("stages", {})
                commits.append((sm.get("duration_ms", 0.0), st))
    return commits


def load_search_rows(jsonl_path):
    rows = []
    with open(jsonl_path, encoding="utf-8") as f:
        for line in f:
            rec = json.loads(line)
            sm = rec.get("telemetry", {}).get("summary", {})
            st = sm.get("search", {})
            total = rec.get("http_wall_ms") or sm.get("duration_ms", 0.0)
            rows.append((total, st))
    return rows


def _union_ms(intervals):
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


def agfs_read_metrics(run_root):
    """QA 正文读取两项（服务端口径）。

    - http(route=content.read) 记录 = 每次读取的服务端墙钟（重试全部计入）
    - 正文读取（AGFS）= Σ 每请求 AGFS 跨度区间并集
    - 正文读取（服务处理）= Σ max(服务端墙钟 − AGFS 并集, 0)
    返回 dict 或 None（无 agfs_spans.jsonl）。除法由调用方按题数完成。
    """
    root = Path(run_root)
    path = None
    for name in ("agfs_spans.jsonl", "metrics/agfs_spans.jsonl", "raw_metrics/agfs_spans.jsonl"):
        if (root / name).exists():
            path = root / name
            break
    if path is None:
        return None
    http_read, agfs_iv = {}, {}
    with open(path, encoding="utf-8") as f:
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


def write_groups(commits):
    """逐 commit 计算 7 组 + 参考行。"""
    g = {
        k: []
        for k in (
            "提交准备",
            "归档摘要(本地)",
            "长期记忆准备",
            "记忆抽取(本地)",
            "流式合并(本地)",
            "长期记忆收尾",
            "关系与提交",
        )
    }
    ref = {"total": [], "local": [], "prefetch": [], "local_net": []}
    for total, st in commits:
        g["提交准备"].append(dm(st, "context_prepare"))
        g["归档摘要(本地)"].append(
            dm(st, "archive_summary.input_prepare") + dm(st, "archive_summary.persist")
        )
        g["长期记忆准备"].append(
            dm(st, "long_term.default_files") + dm(st, "long_term.context_prepare")
        )
        g["记忆抽取(本地)"].append(sum(dm(st, k) for k in EXTRACT_KEYS))
        g["流式合并(本地)"].append(
            dm(st, "long_term.streaming.route") + dm(st, "long_term.streaming.patch_merge")
        )
        g["长期记忆收尾"].append(
            dm(st, "long_term.memory_diff") + dm(st, "long_term.memory_diff_build")
        )
        g["关系与提交"].append(
            dm(st, "active_count_update")
            + max(
                total
                - dm(st, "context_prepare")
                - dm(st, "parallel_extraction")
                - dm(st, "queue_drain"),
                0,
            )
        )
        # 参考行（残差口径）
        arch_model = sum(
            v.get("duration_ms", 0.0)
            for k, v in st.items()
            if k.startswith("archive_summary.") and is_model(k)
        )
        lt_model = sum(
            v.get("duration_ms", 0.0)
            for k, v in st.items()
            if (k.startswith("extract.long_term.") or k.startswith("long_term.streaming."))
            and is_model(k)
        )
        window_wait = sum(
            v.get("duration_ms", 0.0) for k, v in st.items() if k.endswith(".window_wait")
        )
        local = total - max(arch_model, lt_model + window_wait)
        prefetch = dm(st, "extract.long_term.prefetch")
        ref["total"].append(total)
        ref["local"].append(local)
        ref["prefetch"].append(prefetch)
        ref["local_net"].append(local - prefetch)
    return g, ref


def search_groups(rows):
    g = {k: [] for k in ("查询准备", "向量召回", "结果处理", "接口返回处理")}
    ref = {"total": [], "model": [], "local": []}
    for total, st in rows:
        prep = dm(st, "request_prepare") + dm(st, "collection_check")
        vec = dm(st, "vector_retrieval")
        proc = dm(st, "result_processing")
        model = sum(v.get("duration_ms", 0.0) for k, v in st.items() if is_model(k))
        g["查询准备"].append(prep)
        g["向量召回"].append(vec)
        g["结果处理"].append(proc)
        g["接口返回处理"].append(max(total - (prep + vec + proc + model), 0))
        ref["total"].append(total)
        ref["model"].append(model)
        ref["local"].append(total - model)
    return g, ref


def side(g):
    return {k: stat(v) for k, v in g.items()}


def fmt_row(name, a):
    return f"| {name} | {a['avg']:.3f} | {a['p50']:.3f} | {a['p95']:.3f} |"


def build_md(run_root, label):
    wcsv, sjsonl = find_metrics(run_root)
    commits = load_write_commits(wcsv)
    rows = load_search_rows(sjsonl)
    wg, wref = write_groups(commits)
    sg, _ = search_groups(rows)
    W, R = side(wg), side(sg)
    WR = {k: stat(v) for k, v in wref.items()}

    L = []
    L.append(f"# OpenViking 本地写入检索各阶段报告（{label}）\n")
    L.append(f"- 数据来源：`{run_root}`")
    L.append(f"- 样本：写入 {len(commits)} commit、检索 {len(rows)} 题")
    L.append(
        "- 口径：《OpenViking-写入检索各阶段计算口径.md》——写入用任务内部耗时"
        "（summary.duration_ms）；检索用 HTTP 段（http_wall_ms）；"
        "阶段值 stages[key].duration_ms 缺省记 0；残差 max(·,0)；"
        "p50/p95 为线性插值分位。OV 的「本地」为**墙钟残余**口径，"
        "与 memos 侧 thread CPU 口径不可直接相减/相除。\n"
    )

    L.append("## 1. 写入本地 7 组（报告口径）\n")
    L.append("| 写入分组 | 本 run avg (ms/commit) | p50 | p95 |")
    L.append("| --- | ---: | ---: | ---: |")
    for k in W:
        L.append(fmt_row(k, W[k]))
    L.append(f"| **7 组合计** | **{sum(W[k]['avg'] for k in W):.3f}** | | |")
    L.append("")
    L.append("参考行（残差口径，与 7 组是两套口径，不可混用）：\n")
    L.append("| 参考项 | avg | p50 | p95 |")
    L.append("| --- | ---: | ---: | ---: |")
    for k in ("total", "local", "prefetch", "local_net"):
        L.append(
            fmt_row(
                {
                    "total": "总耗时",
                    "local": "local（残差）",
                    "prefetch": "上下文预取",
                    "local_net": "本地净值 = local − prefetch",
                }[k],
                WR[k],
            )
        )
    L.append("")

    L.append("## 2. 检索本地 5 项（服务端口径）\n")
    ar = agfs_read_metrics(run_root)
    if ar and rows:
        n = len(rows)
        five = {
            "查询准备": R["查询准备"]["avg"],
            "向量召回": R["向量召回"]["avg"],
            "结果处理": R["结果处理"]["avg"],
            "正文读取（AGFS）": ar["agfs_sum_ms"] / n,
            "正文读取（服务处理）": ar["service_sum_ms"] / n,
        }
        L.append(f"- content.read 读取 {ar['n_reads']} 次（含重试全部计入，除以 {n} 题）。")
        L.append(
            "- 查询准备/向量召回/结果处理取自同批问题的独立 find 回放；正文读取两项取自 AGFS spans 的"
            " content.read 请求（服务端墙钟与每请求区间并集）。"
        )
        L.append("- 排除项：Query Embedding、客户端侧阶段与 HTTP 墙钟残余。")
        L.append("")
        L.append("| 检索阶段 | 本 run (ms/题) |")
        L.append("| --- | ---: |")
        for k, v in five.items():
            L.append(f"| {k} | {v:.6f} |")
        L.append(f"| **5 项合计** | **{sum(five.values()):.6f}** |")
    else:
        why = []
        if not rows:
            why.append("search_telemetry_raw.jsonl（检索记录）")
        if not ar:
            why.append("agfs_spans.jsonl（AGFS 跨度）")
        L.append(f"- 本 run 缺少 {' 与 '.join(why)}，检索 5 项口径不可计算。")
    L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--label", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()
    label = args.label or Path(args.run_root).name
    md = build_md(args.run_root, label)
    out = Path(args.out) if args.out else Path(args.run_root) / "本地写入检索各阶段报告.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(f"已写入: {out}")


if __name__ == "__main__":
    main()
