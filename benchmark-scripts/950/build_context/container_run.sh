#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# In-container runner for OpenViking v0.5.0 spec A/B (48T64G / 48T96G).
# Containerized port of ov_bisect_20261010/_bisect/run_version.sh v0.5.0.
# 2026-10-21 起 [5/7] 增加 QA 步骤（run_eval.py + complete_missing_qa +
# token_savings），补齐 5 项口径所需数据：qa_results.csv（qa_stages_ms）与
# QA 期 content.read 的 AGFS spans（服务器 agfs_timing 已自动打点）。
# Differences vs the native runner:
#   * wheel + overlay are pre-installed in the image (bisect steps [1-2/8])
#   * numactl node bind runs INSIDE the container (seccomp=unconfined)
#   * curl health check replaced with a python one-liner (slim has no curl)
#   * memory spec (64G/96G) is nominal: this rootless daemon has no cgroup
#     memory controller, so no hard cap exists; RSS is sampled host-side.
# Results land in /runs/<SPEC>_<ts>/ (host-mounted).
set -Eeuo pipefail

# Re-exec the whole runner under numactl so BOTH the server process and the
# client harness (import/search telemetry, whose http_wall_ms includes client
# CPU time) are pinned to the node — matching the native bisect runner, which
# wraps the entire run_pipeline.sh in numactl.
#
# 节点优先级：宿主 run_all.sh 通过 -e OV_NUMA_NODE 注入的最终节点 > config.env 中的
# OV_NUMA_NODE > 默认 3。必须在 re-exec 前解析，并在 source config.env 之后继续沿用
# 同一个值：config.env 里 OV_NUMA_NODE="" 会覆盖 -e 注入值，若之后再用 ${OV_NUMA_NODE:-3}
# 回退，会出现“实际绑 node6、核验与报告记 node3”的不一致。
ROOT=/opt/ov/kit
CFG_NODE=""
if [[ -r "$ROOT/config.env" ]]; then
  CFG_NODE=$(sed -n 's/^OV_NUMA_NODE="\{0,1\}\([^"]*\)"\{0,1\}$/\1/p' "$ROOT/config.env" | tail -1)
fi
FINAL_NUMA_NODE="${OV_NUMA_NODE:-${CFG_NODE:-3}}"
export FINAL_NUMA_NODE

if [[ -z "${OV_NUMACTL_REEXEC:-}" ]]; then
  export OV_NUMACTL_REEXEC=1
  exec numactl --cpunodebind="$FINAL_NUMA_NODE" --membind="$FINAL_NUMA_NODE" bash "$0" "$@"
fi

SPEC="${OV_SPEC:?OV_SPEC not set (48T64G|48T96G)}"
SITE=/opt/ov/site-packages
PY=/usr/local/bin/python3
export PYTHONPATH="$SITE:$ROOT"

set -a
source "$ROOT/config.env"
set +a
# config.env 可能把 OV_NUMA_NODE 置空；恢复为 re-exec 前解析的最终节点，
# 保证绑核、亲和性核验、报告标签使用同一个值。
export OV_NUMA_NODE="$FINAL_NUMA_NODE"
if [[ "${USE_SYSTEM_PROXY:-0}" == 0 ]]; then
  unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY || true
fi

export OPENVIKING_SOURCE_COMMIT="20f9c11362ad"
export OPENVIKING_VERSION_LABEL="v0.5.0 / container $(uname -m) runtime 20f9c11362ad / spec ${SPEC}"
export OPENVIKING_URL="http://127.0.0.1:${SERVICE_PORT:-20666}"
export OPENAI_API_KEY="$LLM_API_KEY"
export OV_AGFS_TIMING=1
export RUN_ROOT="/runs/${SPEC}_$(date +%Y%m%d_%H%M%S)_$$"
export OPENVIKING_CONFIG_FILE="$RUN_ROOT/ov.conf"
export BUILD_REPORTS_FULL=1

mkdir -p "$RUN_ROOT/raw" "$RUN_ROOT/metrics" "$RUN_ROOT/logs" "$RUN_ROOT/reports" "$ROOT/result"
echo "[runner] spec=$SPEC run_root=$RUN_ROOT"

"$PY" - <<'PY'
import os, socket
port = int(os.environ.get("SERVICE_PORT", "20666"))
with socket.socket() as s:
    s.bind(("127.0.0.1", port))
PY

echo "[1/7] 生成配置"
"$PY" "$ROOT/harness/prepare_run.py"
cp "$ROOT/data/locomo10.json" "$RUN_ROOT/raw/locomo10.json"

SERVER_PID=""
REDIS_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
  if [[ -n "$REDIS_PID" ]] && kill -0 "$REDIS_PID" 2>/dev/null; then
    kill -TERM "$REDIS_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'echo "运行失败，证据目录：$RUN_ROOT" >&2' ERR

# ---- CacheFS（PR #2520）：OV_ENABLE_CACHEFS=1 时启用 Redis 缓存后端 ----
# 位置必须在 prepare_run 之后（ov.conf 已生成）、服务启动之前。
if [[ "${OV_ENABLE_CACHEFS:-0}" == 1 ]]; then
  echo "[cachefs] 启动 Redis (127.0.0.1:6379，随 numactl re-exec 继承 node${OV_NUMA_NODE} 绑核)"
  redis-server --save "" --appendonly no --bind 127.0.0.1 --port 6379 --protected-mode no \
    > "$RUN_ROOT/logs/redis.log" 2>&1 &
  REDIS_PID=$!
  ready=0
  for _ in $(seq 1 30); do
    "$PY" -c "import socket;s=socket.socket();s.settimeout(1);s.connect(('127.0.0.1',6379));s.close()" 2>/dev/null && { ready=1; break; }
    kill -0 "$REDIS_PID" 2>/dev/null || { echo "Redis 启动失败：$RUN_ROOT/logs/redis.log" >&2; exit 1; }
    sleep 1
  done
  [[ "$ready" == 1 ]] || { echo "Redis 端口就绪超时" >&2; exit 1; }
  "$PY" - "$RUN_ROOT/ov.conf" <<'PYEOF'
import json, sys
p = sys.argv[1]
conf = json.load(open(p))
conf["cache"] = {"provider": "redis", "params": {
    "mode": "standalone", "endpoints": ["redis://127.0.0.1:6379"],
    "db": 0, "pool_size": 32, "connect_timeout_ms": 1000,
    "command_timeout_ms": 20, "default_ttl_seconds": 3600}}
agfs = conf.setdefault("storage", {}).setdefault("agfs", {})
agfs["cachefs"] = {"backend": "cache", "namespace": "openviking",
                   "max_file_size_bytes": 1048576, "traversal_mode": "backend",
                   "bypass_prefixes": []}
json.dump(conf, open(p, "w"), indent=2, ensure_ascii=False)
print("      [cachefs] ov.conf 已注入 cache(provider=redis) + storage.agfs.cachefs(backend=cache)")
PYEOF
fi

echo "[2/7] 启动服务 (numactl node${OV_NUMA_NODE}, inherited from re-exec)"
"$PY" "$ROOT/harness/agfs_timing.py" --config "$RUN_ROOT/ov.conf" \
  > "$RUN_ROOT/logs/server.stdout.log" 2>&1 &
SERVER_PID=$!

ready=0
for _ in $(seq 1 120); do
  if "$PY" -c "import urllib.request,os; urllib.request.urlopen(os.environ['OPENVIKING_URL']+'/health', timeout=3)" 2>/dev/null; then ready=1; break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || { echo "服务启动失败"; tail -20 "$RUN_ROOT/logs/server.stdout.log" >&2; exit 1; }
  sleep 1
done
[[ "$ready" == 1 ]] || { echo "服务健康检查超时" >&2; exit 1; }
if ! "$PY" "$ROOT/harness/capture_affinity.py" "$SERVER_PID"; then
  echo "[runner] 亲和性核验失败：本次评测不能作为有效绑核证据，已中止" >&2
  exit 1
fi

echo "[3/7] 写入 LoCoMo sample0（带打点）"
SMOKE_ARGS=()
if [[ -n "${OV_SMOKE_SESSIONS:-}" ]]; then
  SMOKE_ARGS=(--sessions "$OV_SMOKE_SESSIONS")
  echo "      [smoke] 仅写入 session $OV_SMOKE_SESSIONS"
fi
"$PY" "$ROOT/harness/import_to_ov.py" \
  --input "$RUN_ROOT/raw/locomo10.json" \
  --success-csv "$RUN_ROOT/metrics/import_success.csv" \
  --error-log "$RUN_ROOT/metrics/import_errors.log" \
  --openviking-url "$OPENVIKING_URL" \
  --sample 0 --force-ingest --clear-ingest-record "${SMOKE_ARGS[@]}" \
  > "$RUN_ROOT/logs/import.log" 2>&1

echo "[4/7] 检索遥测"
"$PY" "$ROOT/harness/capture_search_telemetry.py" > "$RUN_ROOT/logs/search.log" 2>&1

echo "[5/7] 问答评测与判题（QA 152 题：qa_stages_ms 客户端计时 + content.read 的 AGFS 打点在本步产生）"
if [[ -z "${OV_SMOKE_SESSIONS:-}" ]]; then
  "$PY" "$ROOT/benchmark/locomo/openviking/run_eval.py" "$RUN_ROOT/raw/locomo10.json" \
    --output "$RUN_ROOT/metrics/qa_results.csv" \
    --sample 0 --threads "${QA_CONCURRENCY:-8}" \
    --openviking-url "$OPENVIKING_URL" \
    --single-search-context-limit 50 \
    --single-search-rerank-limit 0 \
    --single-search-max-context-chars 30000 \
    --debug-print-model-input \
    > "$RUN_ROOT/logs/qa.log" 2>&1 \
    || echo "      run_eval 主跑异常退出（complete_missing_qa 将补齐失败项）"
  "$PY" "$ROOT/harness/complete_missing_qa.py" > "$RUN_ROOT/logs/qa_repair.log" 2>&1 \
    || echo "      qa_repair 失败"
  "$PY" "$ROOT/harness/token_savings.py" > "$RUN_ROOT/logs/token.log" 2>&1 \
    || echo "      token_savings 跳过/失败"
  # 回答质量评分：judge.py 把 result/reasoning 原地写回 qa_results.csv，
  # build_reports 依赖该列统计正确率，故必须在 [7/7] 出报告之前完成。
  echo "      回答质量评分（judge.py，LoCoMo lenient 口径）"
  "$PY" "$ROOT/benchmark/locomo/openviking/judge.py" \
    --input "$RUN_ROOT/metrics/qa_results.csv" \
    --base-url "$LLM_BASE_URL" --model "$LLM_MODEL" --provider openai \
    --parallel "${JUDGE_CONCURRENCY:-8}" --force \
    > "$RUN_ROOT/logs/judge.log" 2>&1 \
    || echo "      judge 失败（见 logs/judge.log；可手动重跑，见 best_practices §4.3）"
else
  echo "      [smoke] 跳过 QA"
fi

echo "[6/7] 打点覆盖统计"
"$PY" - "$RUN_ROOT" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
found = set()
csv = run / "metrics" / "import_success.csv"
if csv.exists():
    import csv as _csv
    with csv.open(encoding="utf-8-sig", newline="") as h:
        for row in _csv.DictReader(h):
            for item in json.loads(row.get("telemetry_json") or "[]"):
                found.update(item.get("summary", {}).get("write", {}).get("stages", {}))
sfound, rows = set(), 0
jl = run / "metrics" / "search_telemetry_raw.jsonl"
if jl.exists():
    for line in jl.open(encoding="utf-8"):
        rows += 1
        sfound.update(json.loads(line).get("telemetry", {}).get("summary", {}).get("search", {}))
out = {"write_stage_count": len(found), "write_stages": sorted(found),
       "search_rows": rows, "search_stages": sorted(sfound)}
(run / "metrics" / "instrumentation_coverage.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"      write stages={len(found)}  search rows={rows}  search stages={len(sfound)}")
PY

echo "[7/7] 生成报告套件（含 QA 阶段分析；AGFS spans 已含 QA 期 content.read）"
if [[ -z "${OV_SMOKE_SESSIONS:-}" ]]; then
  ( cd "$ROOT/harness" && "$PY" agfs_report.py > "$RUN_ROOT/logs/agfs_report.log" 2>&1 ) || echo "      agfs_report 跳过/失败"
  "$PY" "$ROOT/harness/build_reports.py" > "$RUN_ROOT/logs/build_reports.log" 2>&1 || echo "      build_reports 失败"
else
  echo "      [smoke] 跳过报告生成"
fi

echo "OK $SPEC -> $RUN_ROOT"
