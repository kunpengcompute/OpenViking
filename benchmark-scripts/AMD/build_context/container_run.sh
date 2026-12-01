#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# In-container runner for the OpenViking v0.5.0 spec comparison.
# Mirrors x86_test/_bisect/run_version.sh steps [3/8]..[7/8] (v0.5.0 branch):
#   config -> agfs_timing server -> health -> affinity -> import -> search
#   telemetry -> coverage stats -> AGFS/report builders (best effort).
# CPU/NUMA/memory binding note:
#   The rootless docker daemon runs with "Cgroup Driver: none" — docker's
#   --cpuset-cpus/--memory flags are silently IGNORED (verified: a container
#   started with --cpuset-cpus 0-3 still sees all 384 CPUs). Real 48T binding
#   is therefore enforced IN-CONTAINER via sched_setaffinity (kernel-enforced,
#   inherited by every child process). Memory caps cannot be enforced without
#   cgroups; peak RSS is sampled instead and written as evidence.
# Required mounts:  /run_root  (host RUN_ROOT) and /kit_config/{config,package}.env
# Optional env:     OV_SMOKE_SESSIONS (limit ingestion for smoke runs), SPEC_TAG,
#                   OV_PIN_CPUS (cpu list for the in-container pin, e.g. 0-23,192-215),
#                   OV_CACHE_REDIS_URL (PR2520 RAGFS read cache, e.g. redis://172.17.0.2:6379)
set -Eeuo pipefail
umask 077

# --- real CPU pinning (runs before anything else so every child inherits) ---
if [[ -n "${OV_PIN_CPUS:-}" && -z "${OV_PIN_DONE:-}" ]]; then
  export OV_PIN_DONE=1
  exec /opt/ov-test/x86_test/envs/sweep/bin/python -c '
import os, sys
spec = os.environ["OV_PIN_CPUS"]
cpus = set()
for part in spec.split(","):
    lo, _, hi = part.partition("-")
    cpus.update(range(int(lo), int(hi or lo) + 1))
os.sched_setaffinity(0, sorted(cpus))
print(f"[ov-container] sched_setaffinity pinned to {len(cpus)} CPUs ({spec})", flush=True)
os.execvp(sys.argv[1], sys.argv[1:])
' bash "$0" "$@"
fi

ROOT=/opt/ov-test/x86_test/kit
PY=/opt/ov-test/x86_test/envs/sweep/bin/python
set -a
source /kit_config/config.env
source /kit_config/package.env
set +a

export PYTHONPATH="$ROOT"
export RUN_ROOT="${RUN_ROOT:-/run_root}"
export OPENVIKING_URL="http://127.0.0.1:${SERVICE_PORT:-20666}"
# 版本可参数化（0.4.21 轮传 OV_VERSION=0.4.21 OV_SOURCE_COMMIT=3fca2577520f）
export OPENVIKING_SOURCE_COMMIT="${OV_SOURCE_COMMIT:-20f9c11362ad}"
export OPENVIKING_VERSION_LABEL="v${OV_VERSION:-0.5.0} / $(uname -m) container ${SPEC_TAG:-spec}"
export OPENVIKING_CONFIG_FILE="$RUN_ROOT/ov.conf"
export OPENAI_API_KEY="$LLM_API_KEY"
export OV_AGFS_TIMING=1
export OV_NUMA_NODE=none
unset http_proxy https_proxy all_proxy HTTP_PROXY HTTPS_PROXY ALL_PROXY || true

cd "$ROOT"
mkdir -p "$ROOT/result"

sample_rss() {
  "$PY" - "$1" <<'PY'
import json, sys, time
from pathlib import Path
label = sys.argv[1]
total_kb = 0
procs = 0
for status in Path("/proc").glob("[0-9]*/status"):
    try:
        for line in status.read_text().splitlines():
            if line.startswith("VmRSS:"):
                total_kb += int(line.split()[1])
                procs += 1
                break
    except Exception:
        pass
rec = {"sampled_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "phase": label,
       "processes": procs, "rss_mb": round(total_kb / 1024, 1)}
out = Path("/run_root/metrics/memory_rss_samples.jsonl")
with out.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps(rec) + "\n")
print(f"[ov-container] rss@{label}: {rec['rss_mb']} MB across {procs} processes")
PY
}

mkdir -p "$RUN_ROOT/raw" "$RUN_ROOT/metrics" "$RUN_ROOT/logs" "$RUN_ROOT/reports"
cp "$ROOT/data/locomo10.json" "$RUN_ROOT/raw/locomo10.json"
echo "[ov-container] spec=${SPEC_TAG:-?} run_root=$RUN_ROOT url=$OPENVIKING_URL"

SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    for _ in $(seq 1 20); do
      kill -0 "$SERVER_PID" 2>/dev/null || break
      sleep 1
    done
    kill -KILL "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'echo "[ov-container] 失败，证据目录：$RUN_ROOT" >&2' ERR

echo "[ov-container] 生成配置"
"$PY" "$ROOT/harness/prepare_run.py"

# --- PR2520 RAGFS 读缓存（可选）：OV_CACHE_REDIS_URL 非空时向 ov.conf 注入 ---
# 顶层 cache 段（provider=redis）+ storage.agfs.cachefs.backend=cache。
# 默认不注入（特性关闭），与已定型的 cache-off 基线完全一致；
# 注入后 agfs_utils 会构建 enabled=True 的运行时缓存绑定（RedisCacheConfig 校验）。
if [[ -n "${OV_CACHE_REDIS_URL:-}" ]]; then
  "$PY" - "$RUN_ROOT/ov.conf" "$OV_CACHE_REDIS_URL" <<'PY'
import json, sys
from pathlib import Path
conf_path, url = Path(sys.argv[1]), sys.argv[2]
conf = json.loads(conf_path.read_text(encoding="utf-8"))
conf["cache"] = {"provider": "redis", "params": {
    "mode": "standalone", "endpoints": [url], "db": 0, "pool_size": 32,
    "connect_timeout_ms": 2000, "command_timeout_ms": 200,
    "default_ttl_seconds": 3600}}
conf["storage"].setdefault("agfs", {})["cachefs"] = {"backend": "cache"}
conf_path.write_text(json.dumps(conf, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"[ov-container] cache enabled: cachefs=cache provider=redis endpoint={url}")
PY
fi

"$PY" - <<'PY'
import os, socket
port = int(os.environ.get("SERVICE_PORT", "20666"))
with socket.socket() as sock:
    sock.bind(("127.0.0.1", port))
PY

echo "[ov-container] 启动服务（agfs_timing 打点入口）"
"$PY" "$ROOT/harness/agfs_timing.py" --config "$RUN_ROOT/ov.conf" \
  > "$RUN_ROOT/logs/server.stdout.log" 2>&1 &
SERVER_PID=$!

health_ok() {
  "$PY" -c '
import os, sys, urllib.request
url = os.environ["OPENVIKING_URL"].rstrip("/") + "/health"
try:
    with urllib.request.urlopen(url, timeout=3) as resp:
        sys.exit(0 if resp.status == 200 else 1)
except Exception:
    sys.exit(1)
'
}

ready=0
for _ in $(seq 1 240); do
  if health_ok; then ready=1; break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || { echo "[ov-container] 服务启动失败" >&2; tail -30 "$RUN_ROOT/logs/server.stdout.log" >&2 || true; exit 1; }
  sleep 1
done
[[ "$ready" == 1 ]] || { echo "[ov-container] 服务健康检查超时" >&2; exit 1; }
echo "[ov-container] 服务就绪 pid=$SERVER_PID"

"$PY" "$ROOT/harness/capture_affinity.py" "$SERVER_PID" || true

SMOKE_ARGS=()
if [[ -n "${OV_SMOKE_SESSIONS:-}" ]]; then
  SMOKE_ARGS=(--sessions "$OV_SMOKE_SESSIONS")
  echo "[ov-container] smoke 模式：仅写入 $OV_SMOKE_SESSIONS 个 session"
fi

echo "[ov-container] 写入 LoCoMo sample0"
"$PY" "$ROOT/harness/import_to_ov.py" \
  --input "$RUN_ROOT/raw/locomo10.json" \
  --success-csv "$RUN_ROOT/metrics/import_success.csv" \
  --error-log "$RUN_ROOT/metrics/import_errors.log" \
  --openviking-url "$OPENVIKING_URL" \
  --sample 0 --force-ingest --clear-ingest-record "${SMOKE_ARGS[@]}" \
  > "$RUN_ROOT/logs/import.log" 2>&1
echo "[ov-container] 写入完成"
sample_rss after_import

echo "[ov-container] 检索遥测"
"$PY" "$ROOT/harness/capture_search_telemetry.py" > "$RUN_ROOT/logs/search.log" 2>&1
echo "[ov-container] 检索完成"
sample_rss after_search

# --- [10/13]~[12/13] QA（run_full.sh 同参数；非 smoke 默认执行，OV_NO_QA=1 跳过） ---
# 产出检索 5 项明细所需的全部原料：qa_stages_ms（客户端初始化/候选筛选/重排/
# 上下文组装）、每题 openviking_telemetry（查询准备/向量召回/结果处理）、
# content.read spans（正文读取 AGFS/服务处理）。
QA_RAN=0
if [[ -z "${OV_SMOKE_SESSIONS:-}" && -z "${OV_NO_QA:-}" ]]; then
  QA_RAN=1
  echo "[ov-container] [10/13] 问答并补齐失败项"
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
  echo "[ov-container] [11/13] Token对照"
  "$PY" "$ROOT/harness/token_savings.py" >"$RUN_ROOT/logs/token.log" 2>&1
  echo "[ov-container] [12/13] 回答质量评分"
  "$PY" "$ROOT/benchmark/locomo/openviking/judge.py" \
    --input "$RUN_ROOT/metrics/qa_results.csv" \
    --base-url "$LLM_BASE_URL" --model "$LLM_MODEL" --provider openai \
    --parallel "${JUDGE_CONCURRENCY:-8}" --force \
    >"$RUN_ROOT/logs/judge.log" 2>&1
  sample_rss after_qa
fi

"$PY" - "$RUN_ROOT" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
found, rows = set(), 0
import csv
with (run / "metrics" / "import_success.csv").open(encoding="utf-8-sig", newline="") as h:
    for row in csv.DictReader(h):
        for item in json.loads(row.get("telemetry_json") or "[]"):
            found.update(item.get("summary", {}).get("write", {}).get("stages", {}))
sfound, srows = set(), 0
jl = run / "metrics" / "search_telemetry_raw.jsonl"
if jl.exists():
    for line in jl.open(encoding="utf-8"):
        srows += 1
        sfound.update(json.loads(line).get("telemetry", {}).get("summary", {}).get("search", {}))
out = {"write_stage_count": len(found), "write_stages": sorted(found),
       "search_rows": srows, "search_stages": sorted(sfound)}
(run / "metrics" / "instrumentation_coverage.json").write_text(
    json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
print(f"[ov-container] write stages={len(found)}  search rows={srows}  search stages={len(sfound)}")
PY

if [[ "$QA_RAN" == 1 ]]; then
  "$PY" - "$RUN_ROOT" <<'PY'
import csv, json, sys
from pathlib import Path
run = Path(sys.argv[1])
rows = list(csv.DictReader((run / "metrics" / "qa_results.csv").open(encoding="utf-8-sig", newline="")))
tel_ok = 0
for r in rows:
    try:
        traj = json.loads(r.get("retrieved_uris_by_iteration") or "[]")
        if traj and traj[0].get("openviking_telemetry", {}).get("summary", {}).get("search"):
            tel_ok += 1
    except Exception:
        pass
print(f"[ov-container] qa rows={len(rows)} telemetry_ok={tel_ok}")
if len(rows) != 152:
    raise SystemExit(f"qa rows {len(rows)} != 152")
if tel_ok < 152:
    raise SystemExit(f"openviking_telemetry missing on {152 - tel_ok} rows")
PY
fi

echo "[ov-container] 记忆规模盘点（memory_inventory，供报告附录）"
"$PY" "$ROOT/harness/memory_inventory.py" > "$RUN_ROOT/logs/memory_inventory.log" 2>&1 \
  || echo "[ov-container] memory_inventory 失败（见 logs/memory_inventory.log）"

echo "[ov-container] AGFS 汇总与报告（best effort）"
( cd "$ROOT/harness" && "$PY" agfs_report.py > "$RUN_ROOT/logs/agfs_report.log" 2>&1 ) \
  || echo "[ov-container] agfs_report 跳过/失败"
BUILD_REPORTS_FULL=1 "$PY" "$ROOT/harness/build_reports.py" > "$RUN_ROOT/logs/build_reports.log" 2>&1 \
  || echo "[ov-container] build_reports 失败（见 logs/build_reports.log）"

# read_requests 校验必须在 agfs_report.py 之后：agfs_summary.json 由它生成（全新运行
# 目录此前不存在该文件）。QA 轮的 content.read spans 是 5 项明细的必要原料。
if [[ "$QA_RAN" == 1 ]]; then
  "$PY" - "$RUN_ROOT" <<'PY'
import json, sys
from pathlib import Path
run = Path(sys.argv[1])
agfs = run / "metrics" / "agfs_summary.json"
reads = json.loads(agfs.read_text())["read_requests"] if agfs.exists() else []
print(f"[ov-container] read_requests={len(reads)}")
if not reads:
    raise SystemExit("agfs_summary.json has no read_requests (content.read spans missing)")
PY
fi

echo "[ov-container] OK -> $RUN_ROOT"
