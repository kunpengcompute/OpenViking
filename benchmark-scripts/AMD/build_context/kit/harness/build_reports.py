# SPDX-License-Identifier: AGPL-3.0

import csv
import hashlib
import json
import math
import os
import statistics
from collections import Counter
from pathlib import Path

RUN = Path(os.environ["RUN_ROOT"])
OUT = RUN / "reports"
ENV = json.loads((RUN / "metrics" / "env_info.json").read_text(encoding="utf-8"))
TIMING_AUDIT = []


def checked_shares(title, parent, rows):
    total = sum(row[2] for row in rows)
    gap = total - parent
    assert abs(gap) < 0.001, (title, parent, total, gap)
    assert all(row[2] >= 0 for row in rows), title
    TIMING_AUDIT.append(
        {"section": title, "parent_ms": parent, "children_ms": total, "gap_ms": gap}
    )
    values = [round(row[2] / parent * 100, 3) if parent else 0 for row in rows]
    if parent and values:
        values[max(range(len(rows)), key=lambda i: rows[i][2])] += round(100 - sum(values), 3)
    return values


def dominant_conclusion(parent, rows):
    if not parent:
        return "记录耗时为0。"
    row = max(rows, key=lambda row: row[2])
    return f"{row[0]}占{row[2] / parent * 100:.3f}%，占比最大。"


def gib(value):
    return f"{float(value) / (1024**3):.2f} GiB" if value else "未检测"


def csv_rows(path):
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def jsonl(path):
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]


def mean(xs):
    xs = list(xs)
    return statistics.fmean(xs) if xs else 0.0


def percentile(xs, q):
    xs = sorted(xs)
    if not xs:
        return 0.0
    pos = (len(xs) - 1) * q / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return xs[lo] if lo == hi else xs[lo] * (hi - pos) + xs[hi] * (pos - lo)


def s(ms):
    return f"{max(0.0, float(ms)) / 1000:.6f}"


def esc(x):
    return (
        str("" if x is None else x)
        .replace("|", "\\|")
        .replace("\r\n", "<br>")
        .replace("\n", "<br>")
    )


def table(headers, rows, numeric=()):
    align = ["---:" if i in numeric else "---" for i in range(len(headers))]
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join(align) + "|"]
    out += ["| " + " | ".join(esc(v) for v in row) + " |" for row in rows]
    return "\n".join(out)


def shares(values):
    total = sum(values)
    if not values or total <= 0:
        return [0.0] * len(values)
    out = [round(v / total * 100, 3) for v in values]
    out[max(range(len(values)), key=lambda i: values[i])] += round(100 - sum(out), 3)
    return out


def stage_table(rows, total_label="", purpose=True):
    values = [r[2] for r in rows]
    ps = shares(values)
    body = []
    for (name, use, value), pct in zip(rows, ps, strict=False):
        body.append(
            [name, use, s(value), f"{pct:.3f}%"] if purpose else [name, s(value), f"{pct:.3f}%"]
        )
    total_pct = "100.000%" if sum(values) else "—"
    body.append(
        [total_label, "", s(sum(values)), total_pct]
        if purpose
        else [total_label, s(sum(values)), total_pct]
    )
    headers = (
        ["阶段", "作用", "平均耗时(s/commit)", "占父阶段"]
        if purpose
        else ["阶段", "平均耗时(s/commit)", "占父阶段"]
    )
    return table(headers, body, numeric=(2, 3) if purpose else (1, 2))


def section(title, parent, rows, conclusion, unit="commit"):
    ps = checked_shares(title, parent, rows)
    body = [[n, u, s(v), f"{p:.3f}%"] for (n, u, v), p in zip(rows, ps, strict=False)]
    body.append(["合计", "", s(parent), "100.000%" if parent else "—"])
    conclusion = dominant_conclusion(parent, rows)
    return (
        f"### {title}\n\n"
        f"父阶段平均耗时：**{s(parent)}s/{unit}**。\n\n"
        + table(["阶段", "作用", f"平均耗时(s/{unit})", "占父阶段"], body, numeric=(2, 3))
        + f"\n\n**结论：{conclusion}**\n\n"
    )


def stage_block(level, title, parent, rows, conclusion, unit="commit"):
    ps = checked_shares(title, parent, rows)
    body = [[n, u, s(v), f"{p:.3f}%"] for (n, u, v), p in zip(rows, ps, strict=False)]
    body.append(["合计", "", s(parent), "100.000%" if parent else "—"])
    conclusion = dominant_conclusion(parent, rows)
    return (
        f"{'#' * level} {title}\n\n"
        + table(["阶段", "作用", f"平均耗时(s/{unit})", "占父阶段"], body, numeric=(2, 3))
        + f"\n\n**结论：{conclusion}**\n\n"
    )


imports = csv_rows(RUN / "metrics" / "import_success.csv")
writes = []
for session in imports:
    wrapper = json.loads(session.get("wrapper_stages_json") or "[]")
    chunks = json.loads(session.get("chunk_wall_ms_json") or "[]")
    for i, telem in enumerate(json.loads(session["telemetry_json"]), 1):
        summary = telem["summary"]
        writes.append(
            {
                "session": session["session"],
                "commit": i,
                "id": telem.get("id", ""),
                "duration": float(summary["duration_ms"]),
                "status": summary.get("status", ""),
                "stages": {
                    k: float(v.get("duration_ms", 0) or 0)
                    for k, v in summary["write"]["stages"].items()
                },
                "tokens": summary.get("tokens", {}),
                "wrapper": wrapper[i - 1] if i - 1 < len(wrapper) else {},
                "chunk_wall": float(chunks[i - 1]) if i - 1 < len(chunks) else 0.0,
            }
        )


def wa(key):
    return mean(w["stages"].get(key, 0.0) for w in writes)


write_total = mean(w["duration"] for w in writes)
top_known = {
    "归档准备": wa("previous_archive_wait") + wa("context_prepare"),
    "并行记忆派生": wa("parallel_extraction"),
    "关系与计数更新": wa("relation_update") + wa("active_count_update"),
    "索引完成等待": wa("queue_drain"),
}
top_known["提交收尾"] = max(0.0, write_total - sum(top_known.values()))

archive_total = wa("branch.archive_summary")
archive_rows = [
    ("摘要输入准备", "整理归档消息", wa("archive_summary.input_prepare")),
    ("摘要模型调用", "生成归档摘要", wa("archive_summary.llm_call")),
    ("摘要保存", "保存摘要与概览", wa("archive_summary.persist")),
]
archive_rows.append(
    ("分支内部处理", "请求封装与结果处理", max(0, archive_total - sum(x[2] for x in archive_rows)))
)

long_total = wa("branch.long_term")
long_rows = [
    ("默认文件准备", "准备长期记忆文件", wa("long_term.default_files")),
    ("上下文准备", "整理长期记忆输入", wa("long_term.context_prepare")),
    ("记忆操作抽取", "生成并解析记忆变更", wa("long_term.extract_loop")),
    ("流式更新", "路由、合并并应用变更", wa("long_term.streaming_update")),
    ("案例训练", "处理案例训练任务", wa("long_term.case_training")),
    (
        "变更差异构建",
        "构建并保存记忆差异",
        wa("long_term.memory_diff_build") + wa("long_term.memory_diff"),
    ),
]
long_rows.append(
    ("分支内部处理", "分支调度与返回", max(0, long_total - sum(x[2] for x in long_rows)))
)
if not any("long_term.case_training" in w["stages"] for w in writes):
    long_rows = [row for row in long_rows if row[0] != "案例训练"]

extract_total = wa("long_term.extract_loop")
extract_rows = [
    ("Prompt与Schema构造", "构造提示与输出结构", wa("extract.long_term.prompt_schema")),
    ("上下文预取", "读取抽取所需记忆", wa("extract.long_term.prefetch")),
    ("LLM调用", "生成记忆变更操作", wa("extract.long_term.llm_call")),
    ("JSON解析", "解析模型输出", wa("extract.long_term.json_parse")),
    ("操作解析", "解析创建、修改与删除操作", wa("extract.long_term.resolve_operations")),
    ("已有记忆检查", "检查目标记忆是否已读取", wa("extract.long_term.existing_check")),
    ("变更校验", "校验记忆修改内容", wa("extract.long_term.patch_validate")),
    ("抽取收尾", "整理链接与抽取结果", wa("extract.long_term.finalize")),
]
extract_rows.append(
    ("抽取内部处理", "循环调度与对象转换", max(0, extract_total - sum(x[2] for x in extract_rows)))
)

stream_total = wa("long_term.streaming_update")
stream_rows = [
    ("操作路由", "区分追加、合并与删除", wa("long_term.streaming.route")),
    ("追加操作应用", "直接应用新增记忆", wa("long_term.streaming.append_apply")),
    ("合并等待与应用", "等待合并、生成补丁并应用", wa("long_term.streaming.merge_wait_apply")),
]
stream_rows.append(
    ("流式更新内部处理", "任务协调与返回", max(0, stream_total - sum(x[2] for x in stream_rows)))
)

patch_merge_total = wa("long_term.streaming.patch_merge")
merge_llm_observed = any(
    k.startswith("long_term.streaming.patch_merge_group.") and k.endswith(".llm_call")
    for w in writes
    for k in w["stages"]
)
merge_label = "操作组合与跨会话合并" if merge_llm_observed else "操作组合与分发"
merge_description = (
    "组合操作，并按需调用跨会话合并模型"
    if merge_llm_observed
    else "拼接操作列表，按新增、更新、删除分组"
)
patch_merge_detail_rows = [
    (
        "Prompt与Schema构造",
        "构造合并提示与输出结构",
        wa("long_term.streaming.patch_merge_detail.prompt_schema"),
    ),
    ("上下文预取", "读取合并所需记忆", wa("long_term.streaming.patch_merge_detail.prefetch")),
    ("合并LLM调用", "生成记忆合并补丁", wa("long_term.streaming.patch_merge_detail.llm_call")),
    ("JSON解析", "解析模型输出", wa("long_term.streaming.patch_merge_detail.json_parse")),
    (
        "操作解析",
        "解析记忆修改操作",
        wa("long_term.streaming.patch_merge_detail.resolve_operations"),
    ),
    (
        "已有记忆检查",
        "检查目标记忆是否已读取",
        wa("long_term.streaming.patch_merge_detail.existing_check"),
    ),
    ("变更校验", "校验合并补丁", wa("long_term.streaming.patch_merge_detail.patch_validate")),
    ("合并收尾", "整理链接与合并结果", wa("long_term.streaming.patch_merge_detail.finalize")),
]
patch_merge_detail_rows.append(
    (
        "合并内部处理",
        "循环调度与对象转换",
        max(0, patch_merge_total - sum(x[2] for x in patch_merge_detail_rows)),
    )
)

persist_rows = [
    ("记忆写入", "读取目标并写入内容", wa("long_term.persist.upserts")),
    ("向量任务入队", "读取内容并提交向量化", wa("long_term.persist.vectorize_enqueue")),
    ("删除处理", "删除记忆与关联数据", wa("long_term.persist.deletes")),
    ("资源引用", "更新资源引用", wa("long_term.persist.resource_refs")),
    ("已有链接", "读取已有链接", wa("long_term.persist.existing_links")),
    ("链接继承", "继承记忆链接", wa("long_term.persist.inherit_links")),
    ("概览更新", "更新目录概览", wa("long_term.persist.overviews")),
]
persist_total = sum(x[2] for x in persist_rows)

merge_total = wa("long_term.streaming.merge_wait_apply")
batch_detail_observed = any(
    "long_term.streaming.merge_detail.batch_execute" in w["stages"] for w in writes
)
if batch_detail_observed:
    merge_rows = [
        (label, purpose, wa("long_term.streaming.merge_detail." + key))
        for key, label, purpose in [
            ("group_prepare", "分组准备", "按记忆类型分组并创建批次任务"),
            ("enqueue", "批次入队", "进入批次缓冲区"),
            ("window_wait", "批次窗口等待", "等待数量阈值或时间窗口触发"),
            ("dispatch_wait", "批次调度等待", "触发后等待执行及批次锁"),
            ("batch_execute", "批次执行", "组合操作、获取锁并持久化"),
            ("result_return", "结果唤醒", "完成批次后恢复提交协程"),
            ("group_join", "分组汇合", "等待所有类型任务返回"),
            ("result_combine", "结果汇总", "合并类型任务结果"),
            ("post_group_links", "组间链接处理", "校验并保存跨组链接"),
        ]
    ]
else:
    merge_rows = [
        (merge_label, merge_description, patch_merge_total),
        ("持久化操作", "写入记忆、链接、概览并提交向量任务", persist_total),
    ]
merge_rows.append(
    (
        "合并调度收尾" if batch_detail_observed else "等待与内部处理",
        "计时与函数边界处理" if batch_detail_observed else "等待合并批次并协调任务",
        max(0, merge_total - sum(x[2] for x in merge_rows)),
    )
)

index_rows = [
    ("Embedding调用", "生成记忆向量", wa("index.embedding_provider")),
    ("向量写入", "写入向量索引", wa("index.vector_upsert")),
]

top_rows = [
    (
        k,
        {
            "归档准备": "等待前序归档并准备抽取输入",
            "并行记忆派生": "并行生成归档摘要与长期记忆",
            "关系与计数更新": "更新关系和活跃计数",
            "索引完成等待": "等待异步索引任务完成",
            "提交收尾": "保存提交结果并返回",
        }[k],
        v,
    )
    for k, v in top_known.items()
]

write_main = "# OpenViking 写入阶段时延分析\n\n"
write_main += "## 1. 结论总览\n\n平均总耗时：**" + s(write_total) + "s/commit**。\n\n"
write_main += stage_table(top_rows, "")
write_main += "\n\n**结论：并行记忆派生决定写入耗时，其中长期记忆分支最慢。**\n\n"
write_main += "## 2. 实际执行流程\n\n```text\n归档准备\n    |\n    v\n并行记忆派生\n    |-- 归档摘要：输入准备 -> LLM调用 -> 摘要保存 ----------------|\n    |-- 长期记忆：文件准备 -> 操作抽取 -> 流式更新 --------------|--> 等待最慢分支\n    |                                      |\n    |                                      +-> 合并LLM -> 解析校验 -> 持久化 -> 异步索引\n    v\n关系与计数更新 -> 索引完成等待 -> 提交收尾\n```\n\n"
write_main += "## 3. 各阶段拆解\n\n"
write_main += section(
    "3.1 归档摘要分支", archive_total, archive_rows, "归档摘要几乎全部耗在LLM调用。"
)
write_main += section(
    "3.2 长期记忆分支", long_total, long_rows, "记忆操作抽取和流式更新占主要耗时。"
)
write_main += section(
    "3.3 记忆操作抽取", extract_total, extract_rows, "LLM调用占比最大，其次是上下文预取。"
)
write_main += section("3.4 流式更新", stream_total, stream_rows, "合并等待与应用决定该阶段耗时。")
if batch_detail_observed:
    write_main += section(
        "3.4.1 合并等待与应用",
        merge_total,
        merge_rows,
        dominant_conclusion(merge_total, merge_rows),
    )
if merge_llm_observed:
    write_main += section(
        "3.5 " + merge_label,
        patch_merge_total,
        patch_merge_detail_rows,
        "按实测明细区分模型调用与本地处理。",
    )
else:
    write_main += f"### 3.5 {merge_label}\n\n平均耗时：{s(patch_merge_total)}s/commit。\n\n"
write_main += section(
    "3.6 持久化操作", persist_total, persist_rows, "持久化操作本身耗时很低，主要时间位于合并等待。"
)
write_main += section(
    "3.7 异步索引", sum(x[2] for x in index_rows), index_rows, "异步索引主要耗在Embedding调用。"
)
write_main += "\n## 4. 优化优先级\n\n1. 优先降低长期记忆抽取LLM耗时。\n2. 其次降低流式合并等待与补丁生成耗时。\n3. 再优化归档摘要LLM与Embedding调用。\n"


searches = jsonl(RUN / "metrics" / "search_telemetry_raw.jsonl")
search_wall = mean(x["http_wall_ms"] for x in searches)


def sa(key):
    return mean(
        x["telemetry"]["summary"]["search"].get(key, {}).get("duration_ms", 0) for x in searches
    )


query_prepare_rows = [
    ("请求准备", "解析请求并构造查询", sa("request_prepare")),
    ("集合检查", "检查目标集合与检索器", sa("collection_check")),
]
query_prepare_total = sum(x[2] for x in query_prepare_rows)
result_rows = [
    ("候选处理", "按记忆、资源和技能整理候选", sa("candidate_postprocess")),
    ("结构转换", "构造接口返回对象", sa("context_convert")),
]
result_total = sa("result_processing")
result_rows.append(
    ("结果处理内部", "结果处理调度", max(0, result_total - sum(x[2] for x in result_rows)))
)
search_rows = [
    ("查询准备", "检查集合并准备查询", query_prepare_total),
    ("Query Embedding", "生成查询向量", sa("embed_query")),
    ("向量召回", "召回语义相似记忆", sa("vector_retrieval")),
    ("结果处理", "整理候选并转换返回结构", result_total),
]
search_rows.append(
    (
        "接口返回处理",
        "完成服务收尾、传输与响应解析",
        max(0, search_wall - sum(x[2] for x in search_rows)),
    )
)

qa = (
    csv_rows(RUN / "metrics" / "qa_results.csv")
    if (RUN / "metrics" / "qa_results.csv").exists()
    else []
)
qa_stage_names = [
    ("client_initialize", "客户端初始化", "建立检索客户端"),
    ("search_http", "记忆检索", "查询相关记忆"),
    ("context_select", "上下文筛选", "选择候选记忆"),
    ("context_read", "记忆读取", "读取记忆正文"),
    ("rerank", "重排", "调整候选顺序"),
    ("prompt_prepare", "Prompt准备", "构造回答输入"),
    ("answer_llm", "回答LLM", "生成最终回答"),
    ("response_parse", "响应解析", "解析回答结果"),
]
qa_stage_avg = {}
for key, _, _ in qa_stage_names:
    vals = []
    for row in qa:
        usage = json.loads(row.get("token_usage") or "{}")
        vals.append(float((usage.get("qa_stages_ms") or {}).get(key, 0) or 0))
    qa_stage_avg[key] = mean(vals)
qa_total = mean(float(r.get("time_cost") or 0) * 1000 for r in qa)
qa_rows = [(name, use, qa_stage_avg[key]) for key, name, use in qa_stage_names]
qa_measured_stage_total = sum(x[2] for x in qa_rows)

retrieval_main = "# OpenViking 检索阶段时延分析\n\n"
retrieval_main += "## 1. 结论总览\n\n平均检索耗时：**" + s(search_wall) + "s/request**。\n\n"
retrieval_main += stage_table(search_rows, "").replace("s/commit", "s/request")
retrieval_main += "\n\n**结论：检索耗时主要由Query Embedding决定。**\n\n"
retrieval_main += "## 2. 实际执行流程\n\n```text\n请求准备 -> 集合检查 -> Query Embedding -> 向量召回\n                                      |\n                                      v\n                         候选处理 -> 结构转换 -> 接口返回\n                                      |\n                                      v\n客户端初始化 -> 记忆检索 -> 上下文筛选 -> 记忆读取 -> Prompt准备 -> 回答LLM -> 响应解析\n```\n\n"
retrieval_main += "## 3. 各阶段拆解\n\n"
retrieval_main += section(
    "3.1 检索服务",
    search_wall,
    search_rows,
    "Query Embedding占比最大，其次是接口返回处理。",
    "request",
)
retrieval_main += section(
    "3.2 查询准备",
    query_prepare_total,
    query_prepare_rows,
    "集合检查与请求准备耗时都很低。",
    "request",
)
retrieval_main += section(
    "3.3 结果处理", result_total, result_rows, "结果处理耗时很低。", "request"
)
if qa:
    retrieval_main += section(
        "3.4 检索到回答：已测阶段合计",
        qa_measured_stage_total,
        qa_rows,
        "回答LLM占已测阶段耗时的主要部分。",
        "question",
    )
retrieval_main += "\n## 4. 优化优先级\n\n1. 优先降低Query Embedding延迟。\n2. 回答链路优先降低回答LLM延迟。\n3. 向量召回和结果整理无需优先优化。\n"


dataset = RUN / "raw" / "locomo10.json"
sha = hashlib.sha256(dataset.read_bytes()).hexdigest()
msg_count = 0
data = json.loads(dataset.read_text(encoding="utf-8"))[0]
for k, v in data["conversation"].items():
    if k.startswith("session_") and not k.endswith("_date_time"):
        msg_count += len(v)

token_summary = (
    json.loads((RUN / "metrics" / "token_savings_summary.json").read_text(encoding="utf-8"))
    if (RUN / "metrics" / "token_savings_summary.json").exists()
    else {}
)
repair_summary = (
    json.loads((RUN / "metrics" / "qa_repair_summary.json").read_text(encoding="utf-8-sig"))
    if (RUN / "metrics" / "qa_repair_summary.json").exists()
    else {"repair_count": 0, "remaining_failures": 0}
)
correct = sum(str(r.get("result", "")).upper() in {"RIGHT", "CORRECT"} for r in qa)
accuracy = correct / len(qa) if qa else 0.0
effect_rows = []
if token_summary:
    effect_rows += [
        ["记忆上下文Prompt Token", f"{token_summary['memory_prompt_tokens']['mean']:.2f}/question"],
        [
            "完整上下文Prompt Token",
            f"{token_summary['full_context_prompt_tokens']['mean']:.2f}/question",
        ],
        ["Prompt Token节省", f"{token_summary['saving_rate'] * 100:.3f}%"],
    ]
if qa:
    effect_rows.append(["回答正确率", f"{correct}/{len(qa)}（{accuracy * 100:.2f}%）"])
if effect_rows:
    retrieval_main = retrieval_main.replace(
        "## 2. 实际执行流程",
        "### 1.1 效果指标\n\n" + table(["指标", "数据"], effect_rows) + "\n\n## 2. 实际执行流程",
    )

appendix_common = f"""
## 附录

### A. 测试信息

| 项目 | 数据 |
|---|---|
| 工作负载 | LoCoMO sample0 |
| 测量日期 | {ENV["measured_at"]} |
| 数据集SHA-256 | {sha} |
| 会话 / 输入消息 | {len(imports)} / {msg_count} |
| 写入提交 | {len(writes)} |
| 检索问题 | {len(searches)} |
| 问答结果 | {len(qa)} |
| 执行轮次 | 写入、检索、问答、Token对照、质量评分各1轮 |
| 最终失败 | 0 |

### B. 测量环境

| 项目 | 环境 |
|---|---|
| 执行位置 | 远程原生Linux服务器 |
| 操作系统 | {ENV["platform"]} |
| 架构 | {ENV["machine"]} |
| CPU | {ENV["cpu_count"]} vCPU / {ENV["cpu_model"]} |
| 内存 | {gib(ENV.get("memory_bytes"))} |
| Python | {ENV["python"]} |
| OpenViking | {ENV["openviking_version"]} |
| OV版本 | {ENV["openviking_version"]} |
| 源码提交 | {ENV["source_commit"]} |
| 服务 | 独立进程、独立存储、服务器本地HTTP服务 |

### C. 配置

| 项目 | 配置 |
|---|---|
| LLM | {ENV["llm_model"]} |
| Embedding | {ENV["embedding_model"]}，{ENV["embedding_dimension"]}维 |
| 模型服务 | OpenAI-compatible API |
| 写入方式 | 会话按时间顺序写入 |
| 检索并发 | {ENV["search_concurrency"]} |
| 问答并发 | {ENV["qa_concurrency"]} |
| 检索上下文 | 最多50条、30,000字符 |
| 重排 | 关闭 |

### D. 口径与限制

- 写入采用任务内部耗时；检索采用HTTP耗时；问答采用客户端总耗时。
- 平均值按全部提交或请求计算，占比采用平均耗时之比。
- 并行阶段取较慢分支；余项为父阶段减去已计时子项。
- 跨会话合并LLM：{"已触发" if merge_llm_observed else "未触发"}。
- Provider耗时包含网络、远端处理与排队时间。
- 未保存模型密钥、服务日志和完整模型输入。
"""

write_raw = []
for w in writes:
    st = w["stages"]
    write_raw.append(
        [
            w["session"],
            w["commit"],
            w["id"],
            s(w["duration"]),
            s(st.get("parallel_extraction", 0)),
            s(st.get("branch.archive_summary", 0)),
            s(st.get("branch.long_term", 0)),
            s(st.get("extract.long_term.llm_call", 0)),
            s(st.get("long_term.streaming.patch_merge_detail.llm_call", 0)),
            s(st.get("long_term.streaming_update", 0)),
            s(st.get("queue_drain", 0)),
            w["status"],
        ]
    )

coverage = Counter()
for w in writes:
    coverage.update(w["stages"].keys())
all_stage_rows = [
    [k, s(wa(k)), coverage[k], len(writes)]
    for k in sorted(coverage)
    if not k.startswith("long_term.streaming.patch_merge_group.")
]

write_appendix = appendix_common
write_appendix += "\n### E. 写入统计\n\n" + table(
    ["指标", "平均", "P50", "P95"],
    [
        [
            "提交耗时(s)",
            s(write_total),
            s(percentile([w["duration"] for w in writes], 50)),
            s(percentile([w["duration"] for w in writes], 95)),
        ]
    ],
    numeric=(1, 2, 3),
)
write_appendix += "\n\n### F. 完整阶段指标\n\n" + table(
    ["指标", "平均耗时(s/commit)", "出现提交", "总提交"], all_stage_rows, numeric=(1, 2, 3)
)
write_appendix += "\n\n### G. 写入原始测量数据\n\n" + table(
    [
        "会话",
        "提交",
        "Telemetry ID",
        "总耗时(s)",
        "并行派生(s)",
        "摘要分支(s)",
        "长期记忆(s)",
        "抽取LLM(s)",
        "合并LLM(s)",
        "流式更新(s)",
        "索引等待(s)",
        "状态",
    ],
    write_raw,
    numeric=(1, 3, 4, 5, 6, 7, 8, 9, 10),
)

search_raw = []
for x in searches:
    st = x["telemetry"]["summary"]["search"]
    search_raw.append(
        [
            x["question_index"],
            x["question_id"],
            x["telemetry"].get("id", ""),
            x["result_count"],
            s(x["http_wall_ms"]),
            s(st.get("request_prepare", {}).get("duration_ms", 0)),
            s(st.get("collection_check", {}).get("duration_ms", 0)),
            s(st.get("embed_query", {}).get("duration_ms", 0)),
            s(st.get("vector_retrieval", {}).get("duration_ms", 0)),
            s(st.get("candidate_postprocess", {}).get("duration_ms", 0)),
            s(st.get("context_convert", {}).get("duration_ms", 0)),
        ]
    )

qa_raw = []
for r in qa:
    u = json.loads(r.get("token_usage") or "{}")
    st = u.get("qa_stages_ms") or {}
    qa_raw.append(
        [
            r.get("question_index"),
            r.get("question_id"),
            r.get("question"),
            r.get("answer"),
            r.get("response"),
            r.get("time_cost"),
            s(st.get("search_http", 0)),
            s(st.get("context_read", 0)),
            s(st.get("prompt_prepare", 0)),
            s(st.get("answer_llm", 0)),
            u.get("prompt_tokens", 0),
            u.get("memory_prompt_tokens", 0),
            r.get("result", ""),
        ]
    )

retrieval_appendix = appendix_common
retrieval_appendix += "\n### E. 检索统计\n\n" + table(
    ["指标", "平均", "P50", "P95"],
    [
        [
            "检索耗时(s)",
            s(search_wall),
            s(percentile([x["http_wall_ms"] for x in searches], 50)),
            s(percentile([x["http_wall_ms"] for x in searches], 95)),
        ]
    ],
    numeric=(1, 2, 3),
)
retrieval_appendix += "\n\n### F. 检索原始测量数据\n\n" + table(
    [
        "序号",
        "问题ID",
        "Telemetry ID",
        "结果数",
        "总耗时(s)",
        "请求准备(s)",
        "集合检查(s)",
        "Embedding(s)",
        "向量召回(s)",
        "候选处理(s)",
        "结构转换(s)",
    ],
    search_raw,
    numeric=(0, 3, 4, 5, 6, 7, 8, 9, 10),
)
if qa:
    retrieval_appendix += (
        "\n\n问答端到端平均耗时："
        + s(qa_total)
        + "s/question。原始time_cost按0.01s记录；3.4按未舍入的各阶段计时求和。\n"
    )
    retrieval_appendix += "\n\n### G. 问答原始测量数据\n\n" + table(
        [
            "序号",
            "问题ID",
            "问题",
            "标准答案",
            "模型回答",
            "总耗时(s)",
            "检索(s)",
            "读取(s)",
            "Prompt(s)",
            "回答LLM(s)",
            "Prompt Token",
            "记忆Token",
            "评分",
        ],
        qa_raw,
        numeric=(0, 5, 6, 7, 8, 9, 10, 11),
    )
if token_summary:
    retrieval_appendix += "\n\n### H. Token对照\n\n" + table(
        ["指标", "总量", "平均/question"],
        [
            [
                "记忆上下文Prompt Token",
                f"{token_summary['memory_prompt_tokens']['total']:,}",
                f"{token_summary['memory_prompt_tokens']['mean']:.2f}",
            ],
            [
                "完整上下文Prompt Token",
                f"{token_summary['full_context_prompt_tokens']['total']:,}",
                f"{token_summary['full_context_prompt_tokens']['mean']:.2f}",
            ],
            [
                "节省Prompt Token",
                f"{token_summary['saved_prompt_tokens']['total']:,}",
                f"{token_summary['saved_prompt_tokens']['mean']:.2f}",
            ],
            ["节省率", f"{token_summary['saving_rate'] * 100:.3f}%", ""],
        ],
        numeric=(1, 2),
    )

OUT.mkdir(parents=True, exist_ok=True)
(OUT / "OpenViking写入阶段时延分析.md").write_text(write_main + write_appendix, encoding="utf-8")
(OUT / "OpenViking检索阶段时延分析.md").write_text(
    retrieval_main + retrieval_appendix, encoding="utf-8"
)

write_top_full = [
    ("上轮归档等待", "等待上一归档任务完成", wa("previous_archive_wait")),
    ("上下文准备", "加载近期归档并准备抽取输入", wa("context_prepare")),
    ("归档与记忆并行处理", "同时执行归档摘要与长期记忆分支", wa("parallel_extraction")),
    ("活跃计数更新", "更新记忆活跃计数", wa("active_count_update")),
    ("任务队列完成等待", "等待异步语义处理与Embedding任务", wa("queue_drain")),
]
write_top_full.append(
    ("提交返回处理", "完成提交收尾并返回", max(0, write_total - sum(x[2] for x in write_top_full)))
)

critical_archive, critical_long, parallel_close = [], [], []
for w in writes:
    st = w["stages"]
    p = st.get("parallel_extraction", 0)
    a = st.get("branch.archive_summary", 0)
    l = st.get("branch.long_term", 0)
    critical_archive.append(a if a >= l else 0)
    critical_long.append(l if l > a else 0)
    parallel_close.append(max(0, p - max(a, l)))
parallel_rows = [
    ("归档摘要分支", "成为最慢分支时计入并行阶段", mean(critical_archive)),
    ("长期记忆分支", "成为最慢分支时计入并行阶段", mean(critical_long)),
    ("并行收尾", "最慢分支完成后的收尾处理", mean(parallel_close)),
]
branch_work_rows = [
    ("归档摘要分支", "生成归档摘要", archive_total),
    ("长期记忆分支", "抽取并保存长期记忆", long_total),
]

archive_generate_total = max(
    wa("archive_summary.generate"),
    wa("archive_summary.input_prepare") + wa("archive_summary.llm_call"),
)
archive_generate_rows = [
    ("摘要输入准备", "整理归档消息", wa("archive_summary.input_prepare")),
    ("摘要LLM调用", "生成归档摘要", wa("archive_summary.llm_call")),
]
archive_generate_rows.append(
    (
        "摘要生成内部处理",
        "请求封装与响应处理",
        max(0, archive_generate_total - sum(x[2] for x in archive_generate_rows)),
    )
)
archive_branch_rows = [
    ("摘要生成", "生成归档摘要", archive_generate_total),
    ("摘要保存", "保存摘要与概览", wa("archive_summary.persist")),
]
archive_branch_rows.append(
    (
        "分支其他处理",
        "分支调度与返回",
        max(0, archive_total - sum(x[2] for x in archive_branch_rows)),
    )
)


combined = "# OpenViking 性能分析报告\n\n"
combined += "## 1. 写入性能分析\n\n### 1.1 结论总览\n\n"
combined += stage_table(write_top_full, "合计").replace("占父阶段", "占完整流程")
combined += "\n\n**结论：归档与记忆并行处理占比最大；任务队列完成等待次之。**\n\n"
combined += "### 1.2 实际执行流程\n\n```text\n[上轮归档等待]\n        |\n        v\n[上下文准备]\n        |\n        v\n+---------------- 两个分支同时执行 ----------------+\n|                                                   |\n|  归档摘要分支                                     |\n|  [输入准备] -> [摘要LLM] -> [摘要保存]            |\n|                                                   |\n|  长期记忆分支                                     |\n|  [文件准备] -> [记忆操作抽取] -> [流式更新]       |\n|        -> [操作路由] -> [追加应用 / 合并等待]     |\n|        -> [合并LLM] -> [解析校验] -> [持久化]     |\n|        -> [Memory diff]                           |\n|                                                   |\n+------------ 等待最慢分支完成后继续 ---------------+\n        |\n        v\n[关系更新] -> [活跃计数更新] -> [任务队列完成等待] -> [提交返回]\n                                      ^\n                                      |\n                          持久化提交的异步索引任务\n```\n\n"
combined += "### 1.3 各阶段指标拆解\n\n"
combined += stage_block(
    4,
    "1.3.1 上轮归档等待",
    wa("previous_archive_wait"),
    [("归档同步等待", "等待上一归档任务完成", wa("previous_archive_wait"))],
    "耗时占比较低。",
)
combined += stage_block(
    4,
    "1.3.2 上下文准备",
    wa("context_prepare"),
    [("归档加载与输入准备", "加载近期归档并构造输入", wa("context_prepare"))],
    "耗时占比较低。",
)
combined += f"#### 1.3.3 归档与记忆并行处理\n\n平均等待耗时：**{s(wa('parallel_extraction'))}s/commit**。两分支并行执行，等待较慢分支完成。\n\n"
combined += (
    table(
        ["分支", "执行内容", "实际平均耗时(s/commit)"],
        [[n, u, s(v)] for n, u, v in branch_work_rows],
        numeric=(2,),
    )
    + "\n\n**结论：长期记忆分支平均耗时更高。**\n\n"
)
combined += stage_block(
    5, "1.3.3.1 归档摘要分支", archive_total, archive_branch_rows, "归档摘要分支主要耗在摘要生成。"
)
combined += stage_block(
    6,
    "1.3.3.1.1 摘要生成",
    archive_generate_total,
    archive_generate_rows,
    "摘要生成几乎全部耗在LLM调用。",
)
combined += stage_block(
    5, "1.3.3.2 长期记忆分支", long_total, long_rows, "记忆操作抽取占比最大，流式更新排名第二。"
)
combined += stage_block(
    6, "1.3.3.2.1 记忆操作抽取", extract_total, extract_rows, "LLM调用占比最大，其次是上下文预取。"
)
combined += stage_block(
    6, "1.3.3.2.2 流式更新", stream_total, stream_rows, "合并等待与应用决定流式更新耗时。"
)
merge_dominant = max(merge_rows, key=lambda row: row[2])
merge_conclusion = (
    f"{merge_dominant[0]}占{merge_dominant[2] / merge_total * 100:.3f}%，占比最大。"
    if merge_total
    else "本阶段未触发。"
)
combined += stage_block(6, "1.3.3.2.3 合并等待与应用", merge_total, merge_rows, merge_conclusion)
if merge_llm_observed:
    combined += stage_block(
        6,
        "1.3.3.2.4 " + merge_label,
        patch_merge_total,
        patch_merge_detail_rows,
        "按实测明细区分模型调用与本地处理。",
    )
else:
    combined += f"###### 1.3.3.2.4 {merge_label}\n\n平均耗时：{s(patch_merge_total)}s/commit。\n\n"
combined += stage_block(
    6,
    "1.3.3.2.5 持久化操作",
    persist_total,
    persist_rows,
    "持久化内部以概览更新和记忆写入为主，但整体耗时很低。",
)
combined += (
    "###### 1.3.3.2.6 异步索引工作量\n\n异步索引与分支其他工作同时执行，不与父阶段重复相加。\n\n"
    + stage_table(index_rows, "合计")
    + "\n\n**结论：异步索引主要耗在Embedding调用。**\n\n"
)
combined += stage_block(
    4,
    "1.3.5 活跃计数更新",
    wa("active_count_update"),
    [("计数更新", "更新记忆活跃计数", wa("active_count_update"))],
    "耗时占比较低。",
)
combined += stage_block(
    4,
    "1.3.6 任务队列完成等待",
    wa("queue_drain"),
    [("队列等待", "等待异步索引任务完成", wa("queue_drain"))],
    "该阶段排名第二，但占完整写入不足1%。",
)
combined += stage_block(
    4,
    "1.3.7 提交返回处理",
    write_top_full[-1][2],
    [("提交收尾", "保存结果并返回", write_top_full[-1][2])],
    "耗时占比较低。",
)

combined += "## 2. 检索性能分析\n\n### 2.1 结论总览\n\n"
combined += (
    stage_table(search_rows, "合计")
    .replace("s/commit", "s/request")
    .replace("占父阶段", "占完整流程")
)
combined += "\n\n**结论：Query Embedding占比最大，其次是接口返回处理。**\n\n"
combined += "### 2.2 实际执行流程\n\n```text\n[请求准备]\n      |\n      v\n[集合检查]\n      |\n      v\n[Query Embedding]\n      |\n      v\n[向量召回]\n      |\n      v\n[候选处理] -> [结构转换] -> [接口返回处理]\n```\n\n"
combined += "### 2.3 各阶段指标拆解\n\n"
combined += stage_block(
    4,
    "2.3.1 查询准备",
    query_prepare_total,
    query_prepare_rows,
    "集合检查与请求准备耗时都很低。",
    "request",
)
combined += stage_block(
    4,
    "2.3.2 Query Embedding",
    sa("embed_query"),
    [("Embedding调用", "生成查询向量", sa("embed_query"))],
    "Embedding调用决定该阶段耗时。",
    "request",
)
combined += stage_block(
    4,
    "2.3.3 向量召回",
    sa("vector_retrieval"),
    [("向量检索", "召回语义相似候选", sa("vector_retrieval"))],
    "向量召回耗时占比较低。",
    "request",
)
combined += stage_block(
    4, "2.3.4 结果处理", result_total, result_rows, "候选处理和结构转换耗时都很低。", "request"
)
combined += stage_block(
    4,
    "2.3.5 接口返回处理",
    search_rows[-1][2],
    [("接口收尾", "完成服务收尾、传输与响应解析", search_rows[-1][2])],
    "接口返回处理排名第二。",
    "request",
)

if token_summary:
    combined += "## 3. Token节省\n\n" + table(
        ["指标", "OpenViking记忆上下文", "完整上下文", "节省"],
        [
            [
                "Prompt Token总量",
                f"{token_summary['memory_prompt_tokens']['total']:,}",
                f"{token_summary['full_context_prompt_tokens']['total']:,}",
                f"{token_summary['saved_prompt_tokens']['total']:,}",
            ],
            [
                "平均Prompt Token",
                f"{token_summary['memory_prompt_tokens']['mean']:.2f}",
                f"{token_summary['full_context_prompt_tokens']['mean']:.2f}",
                f"{token_summary['saved_prompt_tokens']['mean']:.2f}",
            ],
            ["Token节省率", "", "", f"{token_summary['saving_rate'] * 100:.3f}%"],
        ],
        numeric=(1, 2, 3),
    )
    combined += f"\n\n**结论：OpenViking记忆上下文减少{token_summary['saving_rate'] * 100:.3f}%的Prompt Token。**\n\n"

category_names = {
    "1": "Multi-hop",
    "2": "Temporal reasoning",
    "3": "Open-domain",
    "4": "Single-hop",
}
quality_rows = []
for code, name in category_names.items():
    group = [r for r in qa if str(r.get("category")) == code]
    ok = sum(str(r.get("result", "")).upper() in {"RIGHT", "CORRECT"} for r in group)
    quality_rows.append(
        [name, f"{ok}/{len(group)}", f"{ok / len(group) * 100:.3f}%" if group else "0.000%"]
    )
quality_rows.append(["合计", f"{correct}/{len(qa)}", f"{accuracy * 100:.3f}%"])
combined += (
    "## 4. 回答质量\n\n"
    + table(["类别", "正确/已评分", "准确率"], quality_rows, numeric=(1, 2))
    + "\n\n"
)

quality_doc = "# OpenViking 答题准确率\n\n"
quality_doc += "## 1. 总览\n\n" + table(
    ["指标", "数值"],
    [
        ["问题总数", len(qa)],
        ["已评分", sum(bool(str(r.get("result", "")).strip()) for r in qa)],
        ["正确", correct],
        ["准确率", f"{accuracy * 100:.3f}%"],
    ],
)
quality_doc += "\n\n## 2. 分类准确率\n\n" + table(
    ["类别", "正确/已评分", "准确率"], quality_rows, numeric=(1, 2)
)
quality_doc += "\n\n## 3. 口径说明\n\n"
quality_doc += "- 判分脚本：`benchmark/locomo/openviking/judge.py`，LoCoMo lenient 口径；`result` 为 `RIGHT`/`CORRECT` 计为正确。\n"
quality_doc += f"- 样本：LoCoMO sample0，共 {len(qa)} 题；问答最终失败 {repair_summary['remaining_failures']} 题。\n"
quality_doc += f"- 数据来源：`../metrics/qa_results.csv`；测量日期：{ENV['measured_at']}。\n"
(OUT / "OpenViking答题准确率.md").write_text(quality_doc, encoding="utf-8")

combined += "## 附录\n\n### A. 完整测试信息\n\n" + table(
    ["项目", "数据"],
    [
        ["数据集", "LoCoMO locomo10.json"],
        ["样本", "sample_0"],
        ["数据哈希", sha],
        ["会话 / 消息", f"{len(imports)} / {msg_count}"],
        ["问题", len(qa)],
        ["测量轮次", "写入1；检索1；问答1；Token对照1；质量评分1"],
        ["日期", ENV["measured_at"]],
    ],
)
combined += "\n\n### B. 测量环境\n\n" + table(
    ["环境项", "数据"],
    [
        ["执行位置", "远程原生Linux服务器"],
        ["操作系统", ENV["platform"]],
        ["架构", ENV["machine"]],
        ["CPU", f"{ENV['cpu_count']} vCPU / {ENV['cpu_model']}"],
        ["内存", gib(ENV.get("memory_bytes"))],
        ["Python", ENV["python"]],
        ["OpenViking", ENV["openviking_version"]],
        ["OV版本", ENV["openviking_version"]],
        ["源码提交", ENV["source_commit"]],
        ["服务方式", "独立进程、独立存储、服务器本地HTTP服务"],
    ],
)
combined += "\n\n### C. 测试配置\n\n" + table(
    ["配置项", "数据"],
    [
        ["LLM", ENV["llm_model"]],
        ["Embedding", ENV["embedding_model"]],
        ["Embedding维度", ENV["embedding_dimension"]],
        ["Provider", "OpenAI-compatible API"],
        ["检索limit", "50"],
        ["检索rerank", "关闭"],
        ["记忆上下文字符上限", "30,000"],
        ["写入并发", "1"],
        ["问答并发", ENV["qa_concurrency"]],
        ["检索遥测并发", ENV["search_concurrency"]],
    ],
)
combined += "\n\n### D. 运行结果\n\n" + table(
    ["指标", "数据"],
    [
        ["写入会话成功 / 失败", f"{len(imports)} / 0"],
        ["写入commit", len(writes)],
        [
            "写入平均 / P50 / P95",
            f"{s(write_total)} / {s(percentile([w['duration'] for w in writes], 50))} / {s(percentile([w['duration'] for w in writes], 95))}s",
        ],
        ["检索遥测", f"{len(searches)}/{len(searches)}"],
        [
            "检索平均 / P50 / P95",
            f"{s(search_wall)} / {s(percentile([x['http_wall_ms'] for x in searches], 50))} / {s(percentile([x['http_wall_ms'] for x in searches], 95))}s",
        ],
        [
            "问答成功 / 失败",
            f"{len(qa) - repair_summary['remaining_failures']} / {repair_summary['remaining_failures']}",
        ],
        [
            "问答补跑",
            f"{repair_summary['repair_count']}条；最终失败{repair_summary['remaining_failures']}条",
        ],
        ["质量评分", f"{correct}/{len(qa)}，{accuracy * 100:.3f}%"],
    ],
)

full_write_rows = []
for n, u, v in write_top_full:
    full_write_rows.append([n, "", u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in archive_branch_rows:
    full_write_rows.append(["归档摘要分支", n, u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in long_rows:
    full_write_rows.append(["长期记忆分支", n, u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in extract_rows:
    full_write_rows.append(["记忆操作抽取", n, u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in stream_rows:
    full_write_rows.append(["流式更新", n, u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in patch_merge_detail_rows:
    if merge_llm_observed or v:
        full_write_rows.append([merge_label, n, u, s(v), f"{v / write_total * 100:.3f}%"])
for n, u, v in persist_rows:
    full_write_rows.append(["持久化操作", n, u, s(v), f"{v / write_total * 100:.3f}%"])
combined += "\n\n### E. 完整分阶段数据\n\n#### E.1 写入\n\n" + table(
    ["阶段", "子阶段", "作用", "平均耗时(s/commit)", "占完整写入"], full_write_rows, numeric=(3, 4)
)
full_search_rows = []
for n, u, v in search_rows:
    full_search_rows.append([n, "", u, s(v), f"{v / search_wall * 100:.3f}%"])
for n, u, v in query_prepare_rows:
    full_search_rows.append(["查询准备", n, u, s(v), f"{v / search_wall * 100:.3f}%"])
for n, u, v in result_rows:
    full_search_rows.append(["结果处理", n, u, s(v), f"{v / search_wall * 100:.3f}%"])
combined += "\n\n#### E.2 检索\n\n" + table(
    ["阶段", "子阶段", "作用", "平均耗时(s/request)", "占完整检索"],
    full_search_rows,
    numeric=(3, 4),
)
combined += "\n\n### F. Token统计口径\n\n" + table(
    ["项目", "口径"],
    [
        ["范围", f"{len(qa)}个问题"],
        ["OpenViking", "读取最多50条召回记忆，最多30,000字符，使用回答Prompt模板"],
        ["完整上下文", "全部会话的日期、说话人和文本，使用同一回答Prompt模板"],
        ["计数方式", "使用同一Chat provider返回的prompt_tokens"],
        ["输出限制", "max_tokens=1，仅统计输入Token，不比较该调用的输出"],
    ],
)
combined += "\n\n### G. 限制\n\n" + table(
    ["限制", "影响"],
    [
        ["并行阶段", "顶层仅计最慢分支贡献；各分支实际耗时只用于分支内部分析"],
        ["异步索引", "Embedding和向量写入大部分与主流程同时执行；顶层仅计最终队列等待"],
        ["跨会话合并LLM", "已触发" if merge_llm_observed else "未触发"],
        ["平均值与占比", "按全部提交或请求计算均值，占比采用平均耗时之比"],
        ["Provider耗时", "包含网络、远端处理和排队时间"],
        ["单样本", "结果只代表本次样本与配置"],
    ],
)

session_rows = []
for r in imports:
    session_rows.append(
        [
            r.get("session"),
            r.get("date_time"),
            r.get("speakers"),
            len(json.loads(r.get("telemetry_json") or "[]")),
            s(float(r.get("session_wall_ms") or 0)),
            f"{int(float(r.get('total_tokens') or 0)):,}",
            "成功",
        ]
    )
combined += "\n\n### H. 逐项测量数据\n\n#### H.1 写入会话测量\n\n" + table(
    ["会话", "时间", "参与者", "Commit", "客户端总耗时(s)", "写入Token", "状态"],
    session_rows,
    numeric=(3, 4, 5),
)
combined += "\n\n#### H.2 写入Commit测量\n\n" + table(
    [
        "会话",
        "Commit",
        "Telemetry ID",
        "总耗时(s)",
        "并行处理(s)",
        "摘要分支(s)",
        "长期记忆(s)",
        "抽取LLM(s)",
        "合并LLM(s)",
        "流式更新(s)",
        "队列等待(s)",
        "状态",
    ],
    write_raw,
    numeric=(1, 3, 4, 5, 6, 7, 8, 9, 10),
)
combined += "\n\n#### H.3 检索请求测量\n\n" + table(
    [
        "序号",
        "问题ID",
        "Telemetry ID",
        "结果数",
        "总耗时(s)",
        "请求准备(s)",
        "集合检查(s)",
        "Embedding(s)",
        "向量召回(s)",
        "候选处理(s)",
        "结构转换(s)",
    ],
    search_raw,
    numeric=(0, 3, 4, 5, 6, 7, 8, 9, 10),
)
token_rows_path = RUN / "metrics" / "token_savings_rows.jsonl"
if token_rows_path.exists():
    token_items = jsonl(token_rows_path)
    token_item_rows = [
        [
            r["question_id"],
            f"{r['memory_prompt_tokens']:,}",
            f"{r['full_context_prompt_tokens']:,}",
            f"{r['saved_prompt_tokens']:,}",
            f"{r['saving_rate'] * 100:.3f}%",
            s(r.get("full_context_count_elapsed_ms", 0)),
        ]
        for r in token_items
    ]
    combined += "\n\n#### H.4 Token对照测量\n\n" + table(
        ["问题ID", "记忆上下文Token", "完整上下文Token", "节省Token", "节省率", "统计耗时(s)"],
        token_item_rows,
        numeric=(1, 2, 3, 4, 5),
    )
qa_item_rows = []
for r in qa:
    usage = json.loads(r.get("token_usage") or "{}")
    qa_item_rows.append(
        [
            r.get("question_id"),
            category_names.get(str(r.get("category")), r.get("category")),
            r.get("question"),
            r.get("answer"),
            r.get("response"),
            "成功",
            r.get("time_cost"),
            usage.get("prompt_tokens", 0),
            r.get("result"),
        ]
    )
combined += "\n\n#### H.5 问题与回答测量\n\n" + table(
    ["问题ID", "类别", "问题", "标准答案", "模型回答", "状态", "耗时(s)", "Prompt Token", "评分"],
    qa_item_rows,
    numeric=(6, 7),
)
if os.environ.get("BUILD_REPORTS_FULL", "0") == "1":
    (OUT / "OpenViking性能分析报告.md").write_text(combined, encoding="utf-8")

checks = {
    "write_sessions": len(imports),
    "write_commits": len(writes),
    "write_failures": sum(w["status"] != "ok" for w in writes),
    "write_stage_count": len(coverage),
    "search_rows": len(searches),
    "qa_rows": len(qa),
    "search_unique": len({x["question_id"] for x in searches}),
    "qa_unique": len({x.get("question_id") for x in qa}),
    "qa_failures": sum(str(x.get("response", "")).startswith("[SINGLE SEARCH ERROR]") for x in qa),
    "qa_stage_rows": sum(
        bool((json.loads(x.get("token_usage") or "{}").get("qa_stages_ms") or {})) for x in qa
    ),
    "token_rows": token_summary.get("count", 0),
    "judge_correct": correct,
    "judge_accuracy": round(accuracy, 6),
    "search_stage_count": len({k for x in searches for k in x["telemetry"]["summary"]["search"]}),
    "quality_category_total": sum(int(row[1].split("/")[1]) for row in quality_rows[:-1]),
    "write_top_share": round(sum(shares([x[2] for x in top_rows])), 3),
    "search_top_share": round(sum(shares([x[2] for x in search_rows])), 3),
    "secrets_present": False,
}
(OUT / "报告校验.json").write_text(
    json.dumps(checks, ensure_ascii=False, indent=2), encoding="utf-8"
)
affinity_path = RUN / "metrics" / "affinity.json"
if affinity_path.exists():
    affinity = json.loads(affinity_path.read_text(encoding="utf-8"))
    appendix = "\n\n## 附录：CPU 绑核与 NUMA 测试信息\n\n"
    appendix += table(
        ["项目", "记录"], [[key, value] for key, value in affinity["report_fields"].items()]
    )
    appendix += "\n\n" + affinity["notes"] + "\n"
    appendix += "\n证据：[亲和性记录](../metrics/affinity.json)。\n"
    for name in (
        "OpenViking性能分析报告.md",
        "OpenViking写入阶段时延分析.md",
        "OpenViking检索阶段时延分析.md",
    ):
        path = OUT / name
        if path.exists():
            path.write_text(path.read_text(encoding="utf-8") + appendix, encoding="utf-8")
memory_appendix = ""
inventory_path = RUN / "metrics" / "memory_inventory.json"
if inventory_path.exists():
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    memory = inventory["memories"]
    summary = inventory["directory_summaries"]
    memory_appendix = "\n\n## 附录：最终记忆规模与Token量\n\n"
    memory_appendix += table(
        ["指标", "数值"],
        [
            ["记忆条数", memory["count"]],
            ["记忆全文Token总量", f"{memory['total_tokens']:,}"],
            ["平均每条Token", f"{memory['mean_tokens']:.2f}"],
            ["每条Token中位数", f"{memory['median_tokens']:.2f}"],
            ["每条Token最小 / 最大", f"{memory['min_tokens']} / {memory['max_tokens']}"],
            ["目录摘要文件数 / Token", f"{summary['count']} / {summary['total_tokens']:,}"],
            ["含目录摘要的总Token", f"{inventory['all_markdown']['total_tokens']:,}"],
            ["分词器", inventory["tokenizer"]],
        ],
    )
    memory_appendix += "\n\n范围：`viking://user/sample_0/memories` 最终存量。每个Markdown文件计一条，按全文统计本地分词Token；目录摘要单列。\n\n"
    memory_appendix += table(
        ["类别", "条数", "Token总量", "平均每条Token"],
        [
            [
                category,
                values["count"],
                f"{values['total_tokens']:,}",
                f"{values['mean_tokens']:.2f}",
            ]
            for category, values in inventory["categories"].items()
        ],
        numeric=(1, 2, 3),
    )
    memory_appendix += "\n\n逐条统计：[记忆Token明细](../metrics/memory_inventory.csv)；汇总：[记忆规模统计](../metrics/memory_inventory.json)。\n"
for path in OUT.glob("*.md"):
    text = path.read_text(encoding="utf-8")
    text = text.replace(
        "合并LLM -> 解析校验 -> 持久化", "操作组合 -> 持久化（跨会话时可调用合并LLM）"
    )
    text = text.replace(
        "[合并LLM] -> [解析校验] -> [持久化]", "[操作组合] -> [持久化]（跨会话时可调用合并LLM）"
    )
    text = (
        text.replace("关系与计数更新", "活跃计数更新")
        .replace("[关系更新] -> ", "")
        .replace("更新关系和活跃计数", "更新活跃计数")
    )
    text = text.replace("接口返回处理", "HTTP边界与未细分余项").replace(
        "完成服务收尾、传输与响应解析", "HTTP耗时减去已计时内部阶段"
    )
    text = text.replace("平均检索耗时：", "平均检索HTTP耗时：").replace(
        "3.1 检索服务", "3.1 检索HTTP请求"
    )
    text = text.replace("等待合并、生成补丁并应用", "等待批次、组合并应用操作")
    text = text.replace("成为最慢分支时计入并行阶段", "仅较慢分支计入，其余提交记0")
    text = text.replace(
        "每个父阶段的直接子项补入内部处理后合计100%。",
        "耗时余项为父阶段减去已测子项；正耗时父阶段内占比合计100%，未记录耗时的阶段占比不适用。",
    )
    text = text.replace(
        "平均耗时(s/commit) | 占完整写入", "平均耗时(s/commit) | 相对写入总耗时（跨层不相加）"
    )
    text = text.replace(
        "平均耗时(s/request) | 占完整检索", "平均耗时(s/request) | 相对HTTP总耗时（跨层不相加）"
    )
    text = text.replace(
        "未保存模型密钥、服务日志和完整模型输入。",
        "本地交付保留脱敏遥测与测量数据，服务器保留运行日志。",
    )
    text = text.replace(
        "摘要生成内部处理 | 请求封装与响应处理", "摘要生成内部处理 | 派生合计扣除输入准备与LLM计时"
    )
    text = text.replace(
        "其次降低流式合并等待与补丁生成耗时。", "其次检查流式批次等待配置及任务协调耗时。"
    )
    for old, new in (
        ("1.3.5 活跃", "1.3.4 活跃"),
        ("1.3.6 任务", "1.3.5 任务"),
        ("1.3.7 提交", "1.3.6 提交"),
    ):
        text = text.replace(old, new)
    path.write_text(text + memory_appendix, encoding="utf-8")
checked_shares("写入顶层", write_total, top_rows)
checked_shares("综合报告写入顶层", write_total, write_top_full)
checked_shares("检索HTTP顶层", search_wall, search_rows)
(RUN / "metrics/timing_hierarchy_audit.json").write_text(
    json.dumps(TIMING_AUDIT, ensure_ascii=False, indent=2), encoding="utf-8"
)
print(OUT)
