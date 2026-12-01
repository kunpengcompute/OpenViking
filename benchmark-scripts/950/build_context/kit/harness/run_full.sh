#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

set -Eeuo pipefail
echo "[7/13] 写入LoCoMO sample0"
"$PY" "$ROOT/harness/import_to_ov.py" \
  --input "$RUN_ROOT/raw/locomo10.json" \
  --success-csv "$RUN_ROOT/metrics/import_success.csv" \
  --error-log "$RUN_ROOT/metrics/import_errors.log" \
  --openviking-url "$OPENVIKING_URL" \
  --sample 0 --force-ingest --clear-ingest-record \
  >"$RUN_ROOT/logs/import.log" 2>&1

echo "[8/13] 校验写入打点"
"$PY" - <<'PY'
import csv, json, os
from pathlib import Path
run = Path(os.environ["RUN_ROOT"])
required = {
    "context_prepare", "parallel_extraction",
    "branch.archive_summary", "branch.long_term",
    "archive_summary.input_prepare", "archive_summary.llm_call",
    "archive_summary.persist",
    "long_term.default_files", "long_term.context_prepare",
    "long_term.extract_loop", "long_term.streaming_update",
    "extract.long_term.prompt_schema", "extract.long_term.prefetch",
    "extract.long_term.llm_call", "extract.long_term.json_parse",
    "extract.long_term.resolve_operations", "extract.long_term.existing_check",
    "extract.long_term.patch_validate", "extract.long_term.finalize",
    "long_term.streaming.route", "long_term.streaming.merge_wait_apply",
    "long_term.streaming.patch_merge",
    "long_term.streaming.patch_merge_detail.prompt_schema",
    "long_term.streaming.patch_merge_detail.prefetch",
    "long_term.streaming.patch_merge_detail.llm_call",
    "long_term.streaming.patch_merge_detail.json_parse",
    "long_term.streaming.patch_merge_detail.resolve_operations",
    "long_term.streaming.patch_merge_detail.existing_check",
    "long_term.streaming.patch_merge_detail.patch_validate",
    "long_term.streaming.patch_merge_detail.finalize",
    "long_term.persist.upserts", "long_term.persist.vectorize_enqueue",
    "relation_update", "active_count_update", "queue_drain",
    "index.embedding_provider", "index.vector_upsert",
}
required.discard("relation_update")
merge_detail_required = {key for key in required if key.startswith("long_term.streaming.patch_merge_detail.")}
required -= merge_detail_required
merge_llm_observed = False
found = set()
violations = []
with (run / "metrics" / "import_success.csv").open(encoding="utf-8-sig", newline="") as handle:
    for row in csv.DictReader(handle):
        for item in json.loads(row.get("telemetry_json") or "[]"):
            stages = item.get("summary", {}).get("write", {}).get("stages", {})
            found.update(stages)
            merge_llm_observed |= any(key.startswith("long_term.streaming.patch_merge_group.") and key.endswith(".llm_call") for key in stages)
            parent = float(stages.get("long_term.streaming.patch_merge", {}).get("duration_ms", 0) or 0)
            children = sum(
                float(value.get("duration_ms", 0) or 0)
                for key, value in stages.items()
                if key.startswith("long_term.streaming.patch_merge_detail.")
            )
            if parent and children > parent + 5:
                violations.append({"telemetry_id": item.get("id"), "parent_ms": parent, "children_ms": children})
if merge_llm_observed:
    required.update(merge_detail_required)
missing = sorted(required - found)
result = {"release": "0.4.21", "removed_stage": "relation_update", "merge_llm_observed": merge_llm_observed, "required": sorted(required), "found": sorted(required & found), "missing": missing, "parent_child_violations": violations}
(run / "metrics" / "write_instrumentation_validation.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
if missing:
    raise SystemExit(f"打点缺失：{missing}")
if violations:
    raise SystemExit(f"合并阶段子项超过父阶段：{len(violations)}条")
print("写入打点完整")
PY

echo "[9/13] 检索遥测"
"$PY" "$ROOT/harness/capture_search_telemetry.py" >"$RUN_ROOT/logs/search.log" 2>&1
"$PY" - <<'PY'
import json, os
from pathlib import Path
run = Path(os.environ["RUN_ROOT"])
required = {
    "request_prepare", "collection_check", "embed_query", "vector_retrieval",
    "candidate_postprocess", "context_convert", "result_processing",
}
found = set()
rows = 0
with (run / "metrics" / "search_telemetry_raw.jsonl").open(encoding="utf-8") as handle:
    for line in handle:
        rows += 1
        payload = json.loads(line)
        found.update(payload.get("telemetry", {}).get("summary", {}).get("search", {}))
missing = sorted(required - found)
result = {"rows": rows, "required": sorted(required), "found": sorted(required & found), "missing": missing}
(run / "metrics" / "search_instrumentation_validation.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
)
if rows != 152:
    raise SystemExit(f"检索遥测数量错误：{rows}，期望152")
if missing:
    raise SystemExit(f"检索打点缺失：{missing}")
print("检索打点完整")
PY

echo "[10/13] 问答并补齐失败项"
"$PY" "$ROOT/benchmark/locomo/openviking/run_eval.py" "$RUN_ROOT/raw/locomo10.json" \
  --output "$RUN_ROOT/metrics/qa_results.csv" \
  --sample 0 --threads "${QA_CONCURRENCY:-8}" \
  --openviking-url "$OPENVIKING_URL" \
  --single-search-context-limit 50 \
  --single-search-rerank-limit 0 \
  --single-search-max-context-chars 30000 \
  --debug-print-model-input \
  >"$RUN_ROOT/logs/qa.log" 2>&1
"$PY" "$ROOT/harness/complete_missing_qa.py" >"$RUN_ROOT/logs/qa_repair.log" 2>&1

echo "[11/13] Token对照"
"$PY" "$ROOT/harness/token_savings.py" >"$RUN_ROOT/logs/token.log" 2>&1

echo "[12/13] 回答质量评分"
"$PY" "$ROOT/benchmark/locomo/openviking/judge.py" \
  --input "$RUN_ROOT/metrics/qa_results.csv" \
  --base-url "$LLM_BASE_URL" --model "$LLM_MODEL" --provider openai \
  --parallel "${JUDGE_CONCURRENCY:-8}" --force \
  >"$RUN_ROOT/logs/judge.log" 2>&1

echo "[13/13] 生成并校验报告"
"$PY" "$ROOT/harness/memory_inventory.py" >"$RUN_ROOT/logs/memory_inventory.log" 2>&1
"$PY" "$ROOT/harness/build_reports.py"
"$PY" "$ROOT/harness/validate_reports.py" >"$RUN_ROOT/metrics/report_validation.json"
printf '%s\n' "$RUN_ROOT" >"$ROOT/completed_run.txt"

echo
echo "完成。"
echo "$RUN_ROOT/reports/OpenViking性能分析报告.md"
echo "$RUN_ROOT/reports/OpenViking写入阶段时延分析.md"
echo "$RUN_ROOT/reports/OpenViking检索阶段时延分析.md"
