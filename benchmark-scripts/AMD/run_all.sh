#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# 一键评测入口（与 950 套件同名同流程）：
#   配置检查 → 构建镜像 → smoke + 48T96G 全量评测 → 分析 → 生成与 950 相同的两份报告
#
# 用法：bash run_all.sh
# 前提：包自包含；已进入 rootless docker 环境（docker info 能通）。
# 可选环境变量：REBUILD=1 强制重建镜像；OV_REANALYZE=1 仅按已有日志重算；
#              OV_SPECS=64g,96g 复现双规格；OV_ROUND_TAG 给运行/报告目录加后缀。
set -Eeuo pipefail
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CFG="$PKG/config/config.env"
TAG="${OV_IMAGE_TAG:-ov-benchmark:0.5.0-amd}"
DOCKERFILE="${OV_DOCKERFILE:-$PKG/build_context/Dockerfile}"

if [[ "${OV_REANALYZE:-0}" != "1" ]]; then
  echo "===== [1/3] 配置检查 ====="
  if [[ ! -f "$CFG" ]]; then
    cp "$PKG/config/config.env.template" "$CFG"
    echo "config.env 不存在，已从模板创建：$CFG"
    echo "→ 请填写 6 个必填项（LLM_BASE_URL / LLM_API_KEY / LLM_MODEL /"
    echo "  EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL），然后重新运行本脚本。"
    exit 1
  fi
  missing=()
  for k in LLM_BASE_URL LLM_API_KEY LLM_MODEL EMBEDDING_BASE_URL EMBEDDING_API_KEY EMBEDDING_MODEL; do
    v="$(grep -E "^${k}=" "$CFG" | tail -1 | cut -d'"' -f2 || true)"
    [[ -n "$v" && "$v" != *"<"* ]] || missing+=("$k")
  done
  if [[ ${#missing[@]} -gt 0 ]]; then
    echo "config.env 有未填写的必填项：${missing[*]}" >&2
    echo "请编辑 $CFG 后重新运行。" >&2
    exit 1
  fi
  echo "config.env 必填项齐全"

  echo "===== [2/3] 构建镜像 ====="
  if [[ "${REBUILD:-0}" == "1" ]] || ! docker image inspect "$TAG" >/dev/null 2>&1; then
    OV_IMAGE_TAG="$TAG" OV_DOCKERFILE="$DOCKERFILE" bash "$PKG/scripts/build_image.sh"
  else
    echo "镜像已存在：$TAG（REBUILD=1 强制重建）"
  fi
else
  echo "===== OV_REANALYZE=1：仅按已有日志重算，跳过配置检查与镜像构建 ====="
fi

mkdir -p "$PKG/runtime/runs" "$PKG/runtime/reports"

echo "===== [3/3] 容器化基准评测（smoke → 全量 → 分析与报告） ====="
OV_IMAGE="$TAG" python3 "$PKG/scripts/ov_spec_compare.py"

echo
echo "全部完成。产物位置："
latest="$(ls -dt "$PKG"/runtime/reports/48T96g_* 2>/dev/null | head -1 || true)"
if [[ -n "$latest" ]]; then
  echo "  报告目录     : $latest/"
  echo "  阶段报告     : $latest/本地写入检索各阶段报告.md"
  echo "  性能评测报告 : $latest/OpenViking-0.5.0-容器绑核性能报告.md"
fi
