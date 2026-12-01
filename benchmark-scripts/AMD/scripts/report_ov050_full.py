#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0

"""OpenViking v0.5.0 容器绑核性能评测报告生成器（单版本完整报告）。

只输出本机 v0.5.0 一版数据，不含任何跨平台/跨版本对比表。

章节：结论总览 / 1 写入链路（流程+7 组+详细阶段）/ 2 检索链路
（流程+服务端 5 项+详细阶段）/ 3 Token 节省 / 附录（指标定义+测试环境）。

用法：
    python3 report_ov050_full.py --run-root <RUN> [--out 输出.md] \
        [--label "容器 48T96G"] [--top-stages 20]
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_local_stages import (  # noqa: E402
    agfs_read_metrics,
    find_metrics,
    is_model,
    load_search_rows,
    load_write_commits,
    search_groups,
    side,
    stat,
    write_groups,
)

# 容器级包装/等待阶段（其耗时包含子阶段、模型调用或窗口等待，
# 不属"本地叶子阶段"口径；streaming.merge_wait_apply 为 ~10s 流式合并
# 窗口等待，streaming_update 为含等待的整体容器）
WRAPPER_STAGES = {
    "parallel_extraction",
    "queue_drain",
    "long_term.extract_loop",
    "long_term.streaming_update",
}


def is_wrapper(name):
    return name in WRAPPER_STAGES or name.startswith("branch.") or "wait" in name


def detail_stages(pairs, stage_dict_key, top=None, model_filter=False, drop_wrappers=False):
    """逐条记录收集各 stage 的 duration_ms → 统计表（按 avg 降序）。"""
    acc = {}
    for _, st in pairs:
        for k, v in st.items():
            if not isinstance(v, dict):
                continue
            if model_filter != is_model(k):
                continue
            if drop_wrappers and is_wrapper(k):
                continue
            acc.setdefault(k, []).append(v.get("duration_ms", 0.0))
    rows = [(k, stat(vs)) for k, vs in acc.items()]
    rows.sort(key=lambda x: -x[1]["avg"])
    return rows[:top] if top else rows


def load_json(run_root, name):
    p = Path(run_root) / "metrics" / name
    if not p.exists():
        p = Path(run_root) / name
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    return None


def five_items(run_root, R, nq):
    """检索服务端 5 项（ms/题）：3 个服务端打点 + 正文读取两项。"""
    ar = agfs_read_metrics(run_root)
    if not ar or not nq:
        return None
    five = {
        "查询准备": R["查询准备"]["avg"],
        "向量召回": R["向量召回"]["avg"],
        "结果处理": R["结果处理"]["avg"],
        "正文读取（AGFS）": ar["agfs_sum_ms"] / nq,
        "正文读取（服务处理）": ar["service_sum_ms"] / nq,
    }
    return {"n": nq, "n_reads": ar["n_reads"], "five": five, "total": sum(five.values())}


def build_md(run_root, label, top_stages):
    wcsv, sjsonl = find_metrics(run_root)
    commits = load_write_commits(wcsv)
    rows = load_search_rows(sjsonl)
    wg, wref = write_groups(commits)
    sg, sref = search_groups(rows)
    W, R = side(wg), side(sg)
    WR, SR = {k: stat(v) for k, v in wref.items()}, {k: stat(v) for k, v in sref.items()}
    NI = five_items(run_root, R, len(rows))
    w7 = sum(W[k]["avg"] for k in W)
    token = load_json(run_root, "token_savings_summary.json")
    env = load_json(run_root, "env_info.json") or {}
    aff = load_json(run_root, "affinity.json") or {}
    snap = load_json(run_root, "config_snapshot.json") or {}
    cov = load_json(run_root, "instrumentation_coverage.json") or {}

    L = []
    L.append(f"# OpenViking v0.5.0 容器绑核性能评测报告（{label}）\n")
    L.append(f"- 数据来源：`{run_root}`")
    L.append(
        f"- 样本：写入 {len(commits)} commit（LoCoMo sample0）、检索 {len(rows)} 题（find 回放）、"
        f"QA {NI['n'] if NI else '—'} 题"
        if NI
        else f"- 样本：写入 {len(commits)} commit（LoCoMo sample0）、检索 {len(rows)} 题（find 回放，未跑 QA）"
    )

    # ---- 结论总览 ----
    L.append("## 结论总览\n")
    L.append("| 指标 | 数值 |")
    L.append("| --- | ---: |")
    L.append(f"| 写入本地 7 组合计 | {w7:.3f} ms/commit |")
    L.append(f"| 写入端到端总耗时（含模型） | {WR['total']['avg']:.1f} ms/commit |")
    if NI:
        L.append(f"| 检索本地（服务端 5 项）合计 | {NI['total']:.3f} ms/题 |")
    if token:
        L.append(f"| Token 节省率 | {token.get('saving_rate', 0) * 100:.1f}% |")
    L.append("")

    # ---- 1 写入链路 ----
    L.append("## 1. 写入链路\n")
    L.append("### 1.1 整体流程\n")
    L.append(
        "每条 commit 的写入链路：提交准备 → （归档摘要分支 ∥ 长期记忆分支）→ 关系与提交。"
        "长期记忆分支内部：文件准备 → 上下文预取 → 记忆抽取（LLM）→ 流式合并 → 记忆 diff → 持久化。"
        "v0.5.0 起归档摘要（Working Memory）默认关闭（PR #5696），单会话批次走本地规则合并。\n"
    )
    L.append("### 1.2 写入本地 7 组分组统计（报告口径）\n")
    L.append("| 写入分组 | avg (ms/commit) | p50 | p95 |")
    L.append("| --- | ---: | ---: | ---: |")
    for k in W:
        L.append(f"| {k} | {W[k]['avg']:.3f} | {W[k]['p50']:.3f} | {W[k]['p95']:.3f} |")
    L.append(f"| **7 组合计** | **{w7:.3f}** | | |")
    L.append("")
    L.append("### 1.3 写入详细本地阶段耗时（Top avg，不含并行容器、等待与模型阶段）\n")
    L.append("| 写入阶段 | avg (ms) | p50 | p95 | 出现次数 |")
    L.append("| --- | ---: | ---: | ---: | ---: |")
    for k, s in detail_stages(
        commits, None, top=top_stages, model_filter=False, drop_wrappers=True
    ):
        L.append(f"| `{k}` | {s['avg']:.3f} | {s['p50']:.3f} | {s['p95']:.3f} | {s['n']} |")
    L.append("")
    L.append("### 1.4 含模型调用参考行（不计入本地口径）\n")
    L.append("| 参考项 | avg | p50 | p95 |")
    L.append("| --- | ---: | ---: | ---: |")
    L.append(
        f"| 端到端总耗时 | {WR['total']['avg']:.1f} | {WR['total']['p50']:.1f} | {WR['total']['p95']:.1f} |"
    )
    L.append(
        f"| local（残差 = 总 − 主模型分支） | {WR['local']['avg']:.1f} | {WR['local']['p50']:.1f} | {WR['local']['p95']:.1f} |"
    )
    L.append(
        f"| 上下文预取 | {WR['prefetch']['avg']:.1f} | {WR['prefetch']['p50']:.1f} | {WR['prefetch']['p95']:.1f} |"
    )
    L.append(
        f"| 本地净值 = local − prefetch | {WR['local_net']['avg']:.1f} | {WR['local_net']['p50']:.1f} | {WR['local_net']['p95']:.1f} |"
    )
    L.append("")
    L.append("主要模型阶段（avg ms/commit）：\n")
    L.append("| 模型阶段 | avg (ms) | p95 |")
    L.append("| --- | ---: | ---: |")
    for k, s in detail_stages(commits, None, top=8, model_filter=True):
        L.append(f"| `{k}` | {s['avg']:.1f} | {s['p95']:.1f} |")
    L.append("")

    # ---- 2 检索链路 ----
    L.append("## 2. 检索链路\n")
    L.append("### 2.1 整体流程\n")
    L.append(
        "find 检索链路：查询准备（request_prepare + collection_check）→ Query Embedding（模型）→ "
        "向量召回（vector_retrieval）→ 结果处理（result_processing）→ 正文读取"
        "（AGFS / 服务处理，取自同轮 QA 的 content.read 请求）。\n"
    )
    L.append("### 2.2 检索本地 5 项分组统计（服务端口径）\n")
    if NI:
        L.append(
            f"- QA 样本 {NI['n']} 题，content.read 读取 {NI['n_reads']} 次"
            f"（含重试全部计入，除以 {NI['n']} 题）。"
        )
        L.append(
            "- 正文读取（AGFS）= 每请求 AGFS 跨度区间并集之和 ÷ 题数；"
            "正文读取（服务处理）= Σ max(服务端墙钟 − AGFS 并集, 0) ÷ 题数。"
        )
        L.append("- 排除项：Query Embedding、客户端侧阶段、HTTP 墙钟残余。\n")
        L.append("| 检索阶段 | 本 run (ms/题) |")
        L.append("| --- | ---: |")
        for k, v in NI["five"].items():
            L.append(f"| {k} | {v:.6f} |")
        L.append(f"| **5 项合计** | **{NI['total']:.6f}** |")
    else:
        L.append(
            "- 本 run 缺少 search_telemetry_raw.jsonl 与/或 agfs_spans.jsonl，"
            "检索服务端 5 项口径不可计算。"
        )
    L.append("")
    L.append("### 2.3 检索详细阶段耗时\n")
    L.append("| 检索阶段 | avg (ms) | p50 | p95 |")
    L.append("| --- | ---: | ---: | ---: |")
    for k, s in detail_stages(rows, None, model_filter=False):
        L.append(f"| `{k}` | {s['avg']:.3f} | {s['p50']:.3f} | {s['p95']:.3f} |")
    L.append("")
    L.append(
        f"参考行：总耗时 {SR['total']['avg']:.1f}、模型阶段（Query Embedding）{SR['model']['avg']:.1f}、"
        f"local（总−模型）{SR['local']['avg']:.3f} ms/题。\n"
    )

    # ---- 3 Token 节省 ----
    L.append("## 3. Token 节省\n")
    if token:
        L.append("| 指标 | 总量 | 平均/题 |")
        L.append("| --- | ---: | ---: |")
        for key, name in (
            ("memory_prompt_tokens", "记忆增强 prompt tokens"),
            ("full_context_prompt_tokens", "全量上下文 prompt tokens"),
            ("saved_prompt_tokens", "节省 prompt tokens"),
        ):
            blk = token.get(key) or {}
            L.append(f"| {name} | {blk.get('total', 0):,} | {blk.get('mean', 0):,.1f} |")
        L.append(f"| **Token 节省率** | | **{token.get('saving_rate', 0) * 100:.1f}%** |")
        L.append(f"\n- QA 样本量：{token.get('count', '—')} 题。")
    else:
        L.append("本 run 未生成 token_savings_summary.json（token_savings 步骤未跑或失败）。\n")

    # ---- 附录 ----
    L.append("## 附录\n")
    L.append("### A.1 指标定义\n")
    L.append(
        "- **写入本地 7 组**：提交准备 / 归档摘要(本地) / 长期记忆准备 / 记忆抽取(本地) / "
        "流式合并(本地) / 长期记忆收尾 / 关系与提交；阶段值取 stages[key].duration_ms，"
        "「关系与提交」含扣除 queue_drain 后的提交残差，残差 max(·,0)。"
        "持久化与向量写入、并行收尾不单列。"
    )
    L.append(
        "- **检索本地 5 项**：查询准备 / 向量召回 / 结果处理 / 正文读取（AGFS）/ "
        "正文读取（服务处理），排除 Query Embedding。"
        "正文读取（服务处理）= max(服务端墙钟 − AGFS 区间并集, 0)。"
    )
    L.append(
        "- 统计口径：avg = 算术平均；p50/p95 = 线性插值分位；写入按 commit 数、检索按题数聚合。\n"
    )
    L.append("### A.2 测试环境与配置\n")
    L.append("| 项目 | 值 |")
    L.append("| --- | --- |")
    if env:
        L.append(
            f"| 主机 | {env.get('hostname', '—')}（{env.get('system', '—')} {env.get('release', '')}） |"
        )
        L.append(f"| CPU | {env.get('cpu_model', '—')} × {env.get('cpu_count', '—')} 逻辑核 |")
        L.append(
            f"| OpenViking | {env.get('openviking_version', '—')}（commit {env.get('source_commit', '—')}） |"
        )
        L.append(f"| 容器内 Python | {env.get('python', '—')} |")
    if aff:
        L.append(
            f"| NUMA 绑定 | node {aff.get('numa_node', '—')}，"
            f"{aff.get('physical_core_count', '—')} 物理核 / {aff.get('logical_cpu_count', '—')} 逻辑核 |"
        )
    llm = snap.get("llm") or {}
    emb = snap.get("embedding") or {}
    if llm:
        L.append(f"| LLM 模型 | {llm.get('model', '—')} |")
    if emb:
        L.append(f"| Embedding 模型 | {emb.get('model', '—')}（dim={emb.get('dimension', '—')}） |")
    L.append(
        f"| 打点覆盖 | 写入 {cov.get('write_stage_count', '—')} 阶段、"
        f"检索 {cov.get('search_rows', '—')} 行 / {len(cov.get('search_stages', []))} 阶段 |"
    )
    L.append(f"| 运行标签 | {label} |")
    L.append("")
    return "\n".join(L) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--run-root", required=True)
    ap.add_argument("--label", default="容器 48T96G")
    ap.add_argument("--out", default=None)
    ap.add_argument("--top-stages", type=int, default=20)
    args = ap.parse_args()
    md = build_md(args.run_root, args.label, args.top_stages)
    out = (
        Path(args.out) if args.out else Path(args.run_root) / "OpenViking-0.5.0-容器绑核性能报告.md"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(md, encoding="utf-8")
    print(f"已写入: {out}")


if __name__ == "__main__":
    main()
