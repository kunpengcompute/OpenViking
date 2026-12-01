#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# opt4-gated 一键入口（与 950 run_all_opt4.sh 对应）。
# 与 run_all.sh 同流程，只替换两处：
#   - 镜像：ov-benchmark:0.5.0-amd-opt4-gated（build_context/Dockerfile.opt4）
#   - 运行/报告目录加 _opt4 后缀，避免覆盖基线结果
# Dockerfile.opt4 显式设置 OPENVIKING_KUNPENG_OPT=1；_kunpeng_opt.enabled()
# 同时校验架构，x86 上优化不生效——用于验证「优化只在 ARM 上生效」。
set -Eeuo pipefail
PKG="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export OV_IMAGE_TAG="${OV_IMAGE_TAG:-ov-benchmark:0.5.0-amd-opt4-gated}"
export OV_DOCKERFILE="${OV_DOCKERFILE:-$PKG/build_context/Dockerfile.opt4}"
export OV_ROUND_TAG="${OV_ROUND_TAG:-_opt4}"
exec bash "$PKG/run_all.sh" "$@"
