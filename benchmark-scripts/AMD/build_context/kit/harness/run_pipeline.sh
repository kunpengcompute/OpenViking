#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

set -Eeuo pipefail
umask 077
cd "$ROOT"
export OPENVIKING_SOURCE_COMMIT="$PACKAGE_SOURCE_COMMIT"
export OPENVIKING_VERSION_LABEL="${PACKAGE_SOURCE_COMMIT:0:8} / $(uname -m) runtime 0.4.21"
export RUN_ROOT="${BENCH_RUN_BASE:-$ROOT/runs}/$(date +%Y%m%d_%H%M%S)_$$"
export OPENVIKING_URL="http://127.0.0.1:${SERVICE_PORT:-20666}"
export OPENVIKING_CONFIG_FILE="$RUN_ROOT/ov.conf"
export OPENAI_API_KEY="$LLM_API_KEY"
export PYTHONPATH="$ROOT"
mkdir -p "$ROOT/result" "$RUN_ROOT/raw" "$RUN_ROOT/metrics" "$RUN_ROOT/logs" "$RUN_ROOT/reports"
printf '%s\n' "$RUN_ROOT" > "$ROOT/latest_run.txt"
"$PY" "$ROOT/harness/storage_preflight.py"
cp "$ROOT/data/locomo10.json" "$RUN_ROOT/raw/locomo10.json"
cp "$RUNTIME/pip_freeze.txt" "$RUN_ROOT/metrics/pip_freeze.txt"
cp "$RUNTIME/runtime_manifest.json" "$RUN_ROOT/metrics/runtime_manifest.json"
cp "$ROOT/SHA256SUMS" "$RUN_ROOT/metrics/package_sha256sums.txt"
SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    kill -TERM "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT
trap 'echo "运行失败，证据目录：$RUN_ROOT" >&2' ERR
"$PY" - <<'PY'
import os, socket
port = int(os.environ.get("SERVICE_PORT", "20666"))
with socket.socket() as sock:
    sock.bind(("127.0.0.1", port))
PY
echo "[1/6] 生成配置：$RUN_ROOT"
"$PY" "$ROOT/harness/prepare_run.py"
echo "[2/6] 本地向量自检"
"$PY" "$ROOT/harness/vector_smoke.py" > "$RUN_ROOT/logs/vector_smoke.log" 2>&1
echo "[3/6] 模型连接自检"
"$PY" "$ROOT/harness/provider_smoke.py" > "$RUN_ROOT/logs/provider_smoke.log" 2>&1
echo "[4/6] 启动服务"
if [[ "${OV_STAGE_DIAGNOSTICS:-0}" == 1 ]]; then
  [[ "$RUN_MODE" == smoke ]] || { echo "Stage diagnostics requires smoke mode" >&2; exit 1; }
  "$PY" "$ROOT/harness/diagnostic_server.py" --config "$RUN_ROOT/ov.conf" > "$RUN_ROOT/logs/server.stdout.log" 2>&1 &
elif [[ "${OV_AGFS_TIMING:-1}" == 1 ]]; then
  "$PY" "$ROOT/harness/agfs_timing.py" --config "$RUN_ROOT/ov.conf" > "$RUN_ROOT/logs/server.stdout.log" 2>&1 &
else
  "$RUNTIME/bin/openviking-server" --config "$RUN_ROOT/ov.conf" > "$RUN_ROOT/logs/server.stdout.log" 2>&1 &
fi
SERVER_PID=$!
ready=0
for _ in $(seq 1 120); do
  if curl --noproxy '*' -fsS "$OPENVIKING_URL/health" >/dev/null 2>&1; then ready=1; break; fi
  kill -0 "$SERVER_PID" 2>/dev/null || { echo "服务启动失败：$RUN_ROOT/logs/server.stdout.log" >&2; exit 1; }
  sleep 1
done
[[ "$ready" == 1 ]] || { echo "服务健康检查超时" >&2; exit 1; }
echo "[5/6] 校验运行亲和性"
"$PY" "$ROOT/harness/capture_affinity.py" "$SERVER_PID"
if [[ "$RUN_MODE" == smoke ]]; then
  echo "[6/6] 最小写入、检索与问答验证"
  "$PY" "$ROOT/harness/smoke_run.py" > "$RUN_ROOT/logs/smoke.log" 2>&1
  if [[ "${OV_AGFS_PROBE:-0}" == 1 ]]; then "$PY" "$ROOT/harness/agfs_probe.py"; fi
  printf '%s\n' "$RUN_ROOT" > "$ROOT/completed_smoke.txt"
  echo "验证完成：$RUN_ROOT/metrics/smoke_validation.json"
else
  echo "[6/6] LoCoMO sample0 完整测试"
  bash "$ROOT/harness/run_full.sh"
fi

"$PY" "$ROOT/harness/agfs_report.py"

if [[ "${RUN_MODE:-full}" == full ]]; then "$PY" "$ROOT/harness/validate_batch_timing.py"; fi
