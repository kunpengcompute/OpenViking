#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# 构建 AMD 评测镜像：直接以 build_context/ 作为 docker build 上下文，
# 目录结构与 950 套件一致（requirements.lock / wheel / kit / overlay / container_run.sh）。
#
#   bash scripts/build_image.sh
#     基线镜像：ov-benchmark:0.5.0-amd（build_context/Dockerfile，overlay/）
#
#   OV_DOCKERFILE="$PWD/build_context/Dockerfile.opt4" \
#   OV_IMAGE_TAG=ov-benchmark:0.5.0-amd-opt4-gated \
#     bash scripts/build_image.sh
#     opt4 镜像：overlay_opt/ + Dockerfile.opt4 内置 OPENVIKING_KUNPENG_OPT=1
#     （_kunpeng_opt.enabled() 校验架构，x86 上优化不生效，用于架构闸门验证）
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG="$(cd "$HERE/.." && pwd)"
CTX="$PKG/build_context"
TAG="${OV_IMAGE_TAG:-ov-benchmark:0.5.0-amd}"
DOCKERFILE="${OV_DOCKERFILE:-$CTX/Dockerfile}"
PIP_INDEX_URL="${PIP_INDEX_URL:-https://repo.huaweicloud.com/repository/pypi/simple}"

command -v docker >/dev/null 2>&1 || {
  echo "docker 不可用：请先进入 rootless docker 环境（docker info 能通即可）" >&2
  exit 1
}
[[ -f "$DOCKERFILE" ]] || { echo "缺少 Dockerfile：$DOCKERFILE" >&2; exit 1; }
for p in requirements.lock wheel kit overlay container_run.sh; do
  [[ -e "$CTX/$p" ]] || { echo "缺少 build_context/$p" >&2; exit 1; }
done

echo "[build] dockerfile=$DOCKERFILE"
echo "[build] context=$CTX"
echo "[build] tag=$TAG (pip: $PIP_INDEX_URL)"
docker build -f "$DOCKERFILE" \
  --build-arg "PIP_INDEX_URL=$PIP_INDEX_URL" \
  -t "$TAG" "$CTX"
echo "[build] done: $TAG"
