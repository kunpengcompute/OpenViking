# SPDX-License-Identifier: AGPL-3.0

import json
import os
import re
from pathlib import Path

run = Path(os.environ["RUN_ROOT"])
out = run / "reports"
required = [
    out / "OpenViking性能分析报告.md",
    out / "OpenViking写入阶段时延分析.md",
    out / "OpenViking检索阶段时延分析.md",
    out / "报告校验.json",
]
for path in required:
    if not path.is_file() or path.stat().st_size == 0:
        raise SystemExit(f"报告缺失：{path}")

for path in required[:3]:
    text = path.read_text(encoding="utf-8")
    body = text.split("## 附录")[0]
    forbidden_main = ["LoCoMO", "sample_0", "测试轮次", "写入commit"]
    if any(term in body for term in forbidden_main):
        raise SystemExit(f"正文包含测试信息：{path.name}")
    if re.search(r"(?<![A-Za-z0-9_])\d+(?:\.\d+)?[eE][+-]?\d+(?![A-Za-z0-9_])", text):
        raise SystemExit(f"报告包含科学计数法：{path.name}")
    if re.search(r"(sk-[A-Za-z0-9]|ark-[A-Za-z0-9]|api[_ -]?key\s*[=:]\s*[^<])", text, re.I):
        raise SystemExit(f"报告疑似包含密钥：{path.name}")

for validation_name in [
    "write_instrumentation_validation.json",
    "search_instrumentation_validation.json",
]:
    validation_path = run / "metrics" / validation_name
    if not validation_path.is_file():
        raise SystemExit(f"打点校验缺失：{validation_name}")
    validation = json.loads(validation_path.read_text(encoding="utf-8"))
    if validation.get("missing"):
        raise SystemExit(f"打点缺失：{validation_name}={validation['missing']}")

vector_path = run / "metrics" / "vector_smoke.json"
if not vector_path.is_file():
    raise SystemExit("向量自检结果缺失")
vector = json.loads(vector_path.read_text(encoding="utf-8"))
if not (
    vector.get("hash_count") == 32
    and vector.get("upsert_count") == 32
    and vector.get("search_count") == 32
    and vector.get("fetch_count") == 32
    and vector.get("top_result_matches") is True
):
    raise SystemExit(f"向量自检结果错误：{vector}")

check = json.loads((out / "报告校验.json").read_text(encoding="utf-8"))
expected = {
    "write_sessions": 19,
    "write_commits": 61,
    "write_failures": 0,
    "search_rows": 152,
    "qa_rows": 152,
    "search_unique": 152,
    "qa_unique": 152,
    "qa_failures": 0,
    "qa_stage_rows": 152,
    "token_rows": 152,
    "search_stage_count": 7,
    "quality_category_total": 152,
    "write_top_share": 100.0,
    "search_top_share": 100.0,
    "secrets_present": False,
}
for key, value in expected.items():
    if check.get(key) != value:
        raise SystemExit(f"校验失败：{key}={check.get(key)!r}，期望{value!r}")

# 模型输出会改变可选的追加、合并、删除和索引分支，不能绑定某次运行的阶段总数。
if int(check.get("write_stage_count", 0)) < 20:
    raise SystemExit(f"校验失败：写入打点过少（{check.get('write_stage_count')!r}）")

combined = required[0].read_text(encoding="utf-8")
for heading in [
    "## 1. 写入性能分析",
    "### 1.2 实际执行流程",
    "### 1.3 各阶段指标拆解",
    "1.3.3.2.4 操作组合",
    "## 2. 检索性能分析",
    "### 2.2 实际执行流程",
    "### 2.3 各阶段指标拆解",
    "## 3. Token节省",
    "## 4. 回答质量",
    "#### H.1 写入会话测量",
    "#### H.2 写入Commit测量",
    "#### H.3 检索请求测量",
    "#### H.4 Token对照测量",
    "#### H.5 问题与回答测量",
]:
    if heading not in combined:
        raise SystemExit(f"综合报告缺少章节：{heading}")

merge_content = (
    ["批次入队", "批次窗口等待", "批次调度等待", "批次执行", "结果唤醒", "合并调度收尾"]
    if "批次窗口等待" in combined
    else ["等待与内部处理"]
)
for required_text in ["跨会话合并LLM", "cl100k_base", *merge_content]:
    if required_text not in combined:
        raise SystemExit(f"综合报告缺少内容：{required_text}")

hierarchy = json.loads((run / "metrics/timing_hierarchy_audit.json").read_text(encoding="utf-8"))
assert hierarchy and all(abs(item["gap_ms"]) < 0.001 for item in hierarchy)
inventory = json.loads((run / "metrics/memory_inventory.json").read_text(encoding="utf-8"))
assert inventory["memories"]["count"] > 0
assert inventory["memories"]["total_tokens"] == sum(
    item["total_tokens"] for item in inventory["categories"].values()
)
check["memory_count"] = inventory["memories"]["count"]
check["memory_tokens"] = inventory["memories"]["total_tokens"]
check["parent_child_checks"] = len(hierarchy)
print(json.dumps(check, ensure_ascii=False, indent=2))
