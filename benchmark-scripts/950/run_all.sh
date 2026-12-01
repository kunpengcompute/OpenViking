#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# ============================================================
# OpenViking v0.5.0 容器化绑核评测包 - 一键部署与评测
# ============================================================
# 用法：
#   bash run_all.sh            # 完整评测（写入 61 commit + 检索 152 题 + QA 152 题 + 报告）
#   bash run_all_opt4.sh       # opt4 版（薄封装，复用本脚本，仅换镜像/报告后缀/开关）
#   SMOKE=1 bash run_all.sh    # 只跑冒烟（1 个 session），不进入全量；全量前默认自动冒烟
#   REBUILD=1 bash run_all.sh  # 强制重建镜像
#   FORCE=1 bash run_all.sh    # 跳过占用检查
#
# 前置条件：
#   1. 已编辑 config/config.env 填好 LLM / Embedding 的地址与 API Key
#   2. aarch64 Linux + 可用 docker（rootless 或 root 均可）
#   3. 宿主机有 python3（用于分析与报告生成，无需任何第三方库）
#
# 全流程（完整模式约 3~4 小时，取决于 LLM 响应速度）：
#   [1/5] 校验配置与环境
#   [2/5] 构建镜像（已存在则跳过）
#   [3/5] 自动冒烟（1 个 session）→ 容器内全量评测（numactl 绑核，7 步协议）
#   [4/5] 分析（bisect 同款 analyze.py → latency.json / 各阶段 csv / 时延报告）
#   [5/5] 报告生成：
#         - 本地写入检索各阶段报告.md（写入 7 组 / 检索服务端 5 项）
#         - OpenViking-0.5.0-容器绑核性能报告.md（完整单版本性能报告）
# ============================================================
set -u

PKG_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
cd "$PKG_DIR"
mkdir -p "$PKG_DIR/runtime/runs" "$PKG_DIR/runtime/reports"

# 入口参数（基线默认值；run_all_opt4.sh 通过环境变量覆盖为 opt4 版本）
IMAGE_NAME="${OV_IMAGE_TAG:-openviking50:bench-kit}"
DOCKERFILE="${OV_DOCKERFILE:-$PKG_DIR/build_context/Dockerfile}"
ROUND_TAG="${OV_ROUND_TAG:-}"
CONTAINER="${OV_CONTAINER_NAME:-ov50-bench}"
LOG_FILE="$PKG_DIR/run_all${ROUND_TAG}.log"

SPEC=$(grep -E '^OV_SPEC_LABEL=' config/config.env | head -1 | cut -d= -f2 | tr -d '"' | tr -d ' ')
SPEC=${SPEC:-48T96G}
TS=$(date +%Y%m%d_%H%M%S)

log()  { echo "[$(date '+%T')] $*" | tee -a "$LOG_FILE"; }
die()  { log "[错误] $*"; exit 1; }

# ---------- [1/5] 校验配置与环境 ----------
log "==== [1/5] 校验配置与环境 ===="

[[ -f config/config.env ]] || die "缺少 config/config.env，请创建并填写"
set -a
# shellcheck disable=SC1091
source config/config.env
set +a

for name in LLM_BASE_URL LLM_API_KEY LLM_MODEL EMBEDDING_BASE_URL EMBEDDING_API_KEY EMBEDDING_MODEL; do
    value="${!name:-}"
    if [[ -z "$value" || "$value" == '""' ]]; then
        die "config/config.env 中 $name 未填写（请编辑 $PKG_DIR/config/config.env）"
    fi
done
log "LLM/Embedding 配置校验通过（模型：$LLM_MODEL / $EMBEDDING_MODEL）"

[[ "$(uname -m)" == "aarch64" ]] || die "本包仅支持 aarch64（当前 $(uname -m)）"
command -v python3 >/dev/null || die "宿主机缺少 python3（分析与报告生成需要）"
command -v docker >/dev/null || die "缺少 docker 命令"

# docker socket 探测：$DOCKER_HOST > config DOCKER_SOCK > 常见 rootless 位置 > 系统默认
if [[ -z "${DOCKER_HOST:-}" ]]; then
    if [[ -n "${DOCKER_SOCK:-}" ]]; then
        export DOCKER_HOST="unix://$DOCKER_SOCK"
    elif [[ -S "$HOME/.local/share/docker/run/docker.sock" ]]; then
        export DOCKER_HOST="unix://$HOME/.local/share/docker/run/docker.sock"
    elif [[ -n "${XDG_RUNTIME_DIR:-}" && -S "$XDG_RUNTIME_DIR/docker.sock" ]]; then
        export DOCKER_HOST="unix://$XDG_RUNTIME_DIR/docker.sock"
    fi
fi
docker info >/dev/null 2>&1 || die "docker 不可用（DOCKER_HOST=${DOCKER_HOST:-系统默认}）。rootless docker 请在 config/config.env 的 DOCKER_SOCK 填 socket 路径"
log "docker 可用（DOCKER_HOST=${DOCKER_HOST:-系统默认}）"

# NUMA 节点：config 指定 > 自动选空闲节点（节点需满足 48T96G 规格）
NUMA_NODE="${OV_NUMA_NODE:-}"
MIN_CPUS="${OV_MIN_CPUS:-48}"
MIN_MEM_GB="${OV_MEMORY_GB:-96}"
MIN_MEM_GB=${MIN_MEM_GB//\"/}
if [[ -z "$NUMA_NODE" || "$NUMA_NODE" == '""' ]]; then
    best_node=""; best_free=0
    for nl in /sys/devices/system/node/node*/cpulist; do
        node=$(basename "$(dirname "$nl")"); node=${node#node}
        n=$(awk -F, '{t=0; for(i=1;i<=NF;i++){split($i,a,"-"); t += (a[2]?a[2]-a[1]+1:1)} print t}' "$nl")
        [[ "$n" -ge "$MIN_CPUS" ]] || continue
        mi="/sys/devices/system/node/node${node}/meminfo"
        total_kb=$(awk '/^Node [0-9]+ MemTotal:/ {print $4}' "$mi" 2>/dev/null)
        free_kb=$(awk '/^Node [0-9]+ MemFree:/ {print $4}' "$mi" 2>/dev/null)
        total_kb=${total_kb:-0}; free_kb=${free_kb:-0}
        [[ "$total_kb" -ge $((MIN_MEM_GB * 1024 * 1024)) ]] || continue
        if [[ "$free_kb" -gt "$best_free" ]]; then best_free=$free_kb; best_node=$node; fi
    done
    [[ -n "$best_node" ]] || die "未找到满足 ${MIN_CPUS} CPU / ${MIN_MEM_GB}G 规格的 NUMA 节点，请在 config/config.env 的 OV_NUMA_NODE 手动指定"
    NUMA_NODE=$best_node
fi
CPU_LIST=$(cat "/sys/devices/system/node/node${NUMA_NODE}/cpulist" 2>/dev/null) \
    || die "NUMA 节点 node${NUMA_NODE} 不存在，请检查 config/config.env 的 OV_NUMA_NODE"
FREE_KB=$(awk '/^Node [0-9]+ MemFree:/ {print $4}' "/sys/devices/system/node/node${NUMA_NODE}/meminfo" 2>/dev/null)
log "NUMA 绑定：node${NUMA_NODE}（cpus ${CPU_LIST}，空闲内存 $(( ${FREE_KB:-0} / 1024 / 1024 ))G）"

# 占用检查
if [[ ${FORCE:-0} != 1 ]]; then
    running=$(docker ps --format '{{.Names}}' 2>/dev/null | grep -cE 'memos|neo4j|qdrant|ov50|ov421' || true)
    if [[ "$running" -gt 0 ]]; then
        die "检测到 $running 个相关容器在运行，先停掉再跑（或 FORCE=1 强制）"
    fi
fi

MEM_GB="${OV_MEMORY_GB:-96}"
MEM_GB=${MEM_GB//\"/}
CACHEFS="${OV_ENABLE_CACHEFS:-0}"
CACHEFS=${CACHEFS//\"/}
MODE="FULL"
if [[ ${SMOKE:-0} == 1 ]]; then
    MODE="SMOKE"; SPEC="SMOKE"
    log "冒烟模式：仅写入 1 个 session，跳过 QA 与报告"
fi

# ---------- [2/5] 构建镜像 ----------
log "==== [2/5] 构建镜像 ===="
if [[ ${REBUILD:-0} == 1 ]] || ! docker image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
    log "开始构建 $IMAGE_NAME（首次需联网装依赖 + 拉基础镜像，约数分钟）"
    OV_IMAGE_TAG="$IMAGE_NAME" OV_DOCKERFILE="$DOCKERFILE" \
        bash "$PKG_DIR/scripts/build_image.sh" 2>&1 | tee -a "$PKG_DIR/build.log"
    [[ ${PIPESTATUS[0]} -eq 0 ]] \
        || die "镜像构建失败，见 $PKG_DIR/build.log（若基础镜像拉不下来，请在 config/config.env 换 BASE_IMAGE；若依赖装不上，请换 PIP_INDEX_URL）"
    log "镜像构建完成"
else
    log "镜像已存在，跳过构建（REBUILD=1 可强制重建）"
fi

# ---------- [3/5] 容器内评测（自动冒烟 → 全量） ----------
run_container() {
    local mode="$1" spec="$2" name="$3" log_suffix="${4:-}" extra=()
    if [[ "$mode" == "SMOKE" ]]; then
        extra=(-e OV_SMOKE_SESSIONS=1)
    fi
    # opt4 入口通过 OV_OPT_ENV=1 注入优化开关；基线不注入
    if [[ "${OV_OPT_ENV:-0}" == "1" ]]; then
        extra+=(
            -e OPENVIKING_KUNPENG_OPT=1
            -e OPENVIKING_PROMPT_SCHEMA_CACHE=1
            -e OPENVIKING_ACL_ENABLED_CACHE=1
            -e OPENVIKING_ACL_ENABLED_CACHE_TTL=3
            -e OPENVIKING_READ_FAST_JSON=1
            -e OPENVIKING_CONTENT_CACHE_TTL=600
        )
    fi
    local log_path="$PKG_DIR/runtime/runs/container${log_suffix}_${TS}.log"
    docker rm -f "$name" >/dev/null 2>&1 || true
    docker run -d --name "$name" \
        --security-opt seccomp=unconfined \
        --memory "${MEM_GB}g" --shm-size 8g \
        -v "$PKG_DIR/runtime/runs:/runs" \
        -v "$PKG_DIR/config/config.env:/opt/ov/kit/config.env" \
        -e OV_SPEC="$spec" \
        -e OV_NUMA_NODE="$NUMA_NODE" \
        -e OV_ENABLE_CACHEFS="$CACHEFS" \
        ${extra[@]+"${extra[@]}"} \
        "$IMAGE_NAME" >> "$LOG_FILE" 2>&1 \
        || return 1

    if [[ "$mode" == "SMOKE" ]]; then
        log "容器 $name 已启动（冒烟：1 个 session，约数分钟）"
    else
        log "容器 $name 已启动（完整模式约 3~4 小时，每 60s 采样 RSS）"
    fi
    while :; do
        if ! docker inspect "$name" >/dev/null 2>&1; then
            log "[错误] 容器意外消失"
            break
        fi
        state=$(docker inspect "$name" --format '{{.State.Status}}')
        [[ "$state" != "running" ]] && { log "容器退出（state=$state）"; break; }
        docker stats --no-stream --format '{{.Name}} {{.MemUsage}}' "$name" \
            >> "$PKG_DIR/runtime/runs/rss${log_suffix}.log" 2>/dev/null
        if docker logs "$name" 2>&1 | grep -q "^OK $spec"; then
            log "容器内评测完成"
            break
        fi
        if docker logs "$name" 2>&1 | grep -q "运行失败"; then
            log "[错误] 容器内评测失败，最近日志："
            docker logs "$name" 2>&1 | tail -20 | tee -a "$LOG_FILE"
            break
        fi
        sleep 60
    done
    docker logs "$name" > "$log_path" 2>&1
    docker rm -f "$name" >/dev/null 2>&1
    grep -q "^OK $spec" "$log_path"
}

# 全量前自动冒烟：1 个 session，验证镜像、依赖与导入链路，失败直接中止
if [[ "$MODE" == "FULL" ]]; then
    log "==== [3/5] 自动冒烟（1 个 session，验证镜像与导入链路）===="
    run_container SMOKE SMOKE "${CONTAINER}-smoke" "_smoke" \
        || die "冒烟失败，详见 runtime/runs/container_smoke_${TS}.log"
    SMOKE_DIR=$(ls -1dt "$PKG_DIR/runtime/runs/SMOKE_"* 2>/dev/null | head -1)
    if [[ -z "$SMOKE_DIR" || ! -s "$SMOKE_DIR/metrics/import_success.csv" ]]; then
        die "冒烟未产出有效导入结果（见 ${SMOKE_DIR:-runtime/runs/container_smoke_${TS}.log}）"
    fi
    log "smoke passed, image validated（$SMOKE_DIR）"
fi

if [[ "$MODE" == "SMOKE" ]]; then
    log "==== [3/5] 容器内冒烟（1 个 session）===="
else
    log "==== [3/5] 容器内全量评测（spec=$SPEC node=$NUMA_NODE mem=${MEM_GB}g）===="
fi
run_container "$MODE" "$SPEC" "$CONTAINER" || true

RUN_DIR=$(ls -1dt "$PKG_DIR/runtime/runs/${SPEC}_"* 2>/dev/null | head -1)
if [[ -z "$RUN_DIR" ]]; then
    die "未找到运行数据目录（runtime/runs/${SPEC}_*），请查 runtime/runs/container_${TS}.log"
fi
if ! grep -q "^OK $SPEC" "$PKG_DIR/runtime/runs/container_${TS}.log"; then
    die "评测未正常完成（缺 OK 标记），原始数据保留在 $RUN_DIR"
fi
log "评测数据目录：$RUN_DIR"

# ---------- [4/5] & [5/5] 分析与报告（冒烟模式跳过）----------
if [[ "$MODE" == "SMOKE" ]]; then
    log "冒烟完成，数据在 $RUN_DIR（未生成报告）"
    exit 0
fi

log "==== [4/5] 分析（analyze.py）===="
OUT_DIR="$PKG_DIR/runtime/reports/${SPEC}${ROUND_TAG}_${TS}"
python3 "$PKG_DIR/scripts/analyze.py" --run-root "$RUN_DIR" \
    --version "container-$SPEC" --out "$OUT_DIR" >> "$LOG_FILE" 2>&1 \
    && log "分析完成 → $OUT_DIR" \
    || log "[错误] analyze.py 失败（详见 run_all${ROUND_TAG}.log），继续生成本地阶段报告"

log "==== [5/5] 报告生成 ===="
python3 "$PKG_DIR/scripts/report_local_stages.py" \
    --run-root "$RUN_DIR" --label "容器 $SPEC" \
    --out "$OUT_DIR/本地写入检索各阶段报告.md" >> "$LOG_FILE" 2>&1 \
    && log "已生成 本地写入检索各阶段报告.md" \
    || log "[错误] 本地阶段报告生成失败"

python3 "$PKG_DIR/scripts/report_ov050_full.py" \
    --run-root "$RUN_DIR" --label "容器 $SPEC（node${NUMA_NODE} 绑核）" \
    --out "$OUT_DIR/OpenViking-0.5.0-容器绑核性能报告.md" >> "$LOG_FILE" 2>&1 \
    && log "已生成 OpenViking-0.5.0-容器绑核性能报告.md" \
    || log "[错误] 性能报告生成失败"

log "==== 全部完成 ===="
log "原始数据：$RUN_DIR"
log "报告目录：$OUT_DIR"
ls -1 "$OUT_DIR" 2>/dev/null | sed 's/^/  - /' | tee -a "$LOG_FILE"
