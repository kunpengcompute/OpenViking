#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# ============================================================
# OpenViking v0.5.0 容器化绑核评测 - opt4 一键入口
# ============================================================
# 与基线共用 run_all.sh 的完整流程，仅通过环境变量切换：
#   - 镜像    openviking50:bench-kit-opt4（build_context/Dockerfile.opt4）
#   - 报告    <规格>_opt4_<时间戳>/ 与 run_all_opt4.log
#   - 容器    ov50-bench-opt4
#   - 开关    注入 OPENVIKING_KUNPENG_OPT=1 等优化子开关
#
# 用法与基线一致：
#   bash run_all_opt4.sh
#   SMOKE=1 bash run_all_opt4.sh
#   REBUILD=1 bash run_all_opt4.sh
# ============================================================
set -Eeuo pipefail

PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

export OV_IMAGE_TAG="${OV_IMAGE_TAG:-openviking50:bench-kit-opt4}"
export OV_DOCKERFILE="${OV_DOCKERFILE:-$PKG_DIR/build_context/Dockerfile.opt4}"
export OV_ROUND_TAG="${OV_ROUND_TAG:-_opt4}"
export OV_CONTAINER_NAME="${OV_CONTAINER_NAME:-ov50-bench-opt4}"
export OV_OPT_ENV="${OV_OPT_ENV:-1}"

exec bash "$PKG_DIR/run_all.sh" "$@"
