#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

# 构建 950 评测镜像：直接以 build_context/ 作为 docker build 上下文。
#
#   bash scripts/build_image.sh
#     基线镜像：openviking50:bench-kit（build_context/Dockerfile，overlay/）
#
#   OV_DOCKERFILE="$PWD/build_context/Dockerfile.opt4" \
#   OV_IMAGE_TAG=openviking50:bench-kit-opt4 \
#     bash scripts/build_image.sh
#     opt4 镜像：overlay_opt/ + Dockerfile.opt4 内置优化开关
#
# 由 run_all.sh 调用；BASE_IMAGE / PIP_INDEX_URL 从 config/config.env 导出的
# 环境变量读取（未设置时用默认值）。
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PKG="$(cd "$HERE/.." && pwd)"
CTX="$PKG/build_context"
TAG="${OV_IMAGE_TAG:-openviking50:bench-kit}"
DOCKERFILE="${OV_DOCKERFILE:-$CTX/Dockerfile}"
BASE_IMAGE="${BASE_IMAGE:-docker.1ms.run/library/python:3.13-slim}"
PIP_INDEX_URL="${PIP_INDEX_URL:-https://repo.huaweicloud.com/repository/pypi/simple}"

command -v docker >/dev/null 2>&1 || {
  echo "docker 不可用：请确认 docker 已安装且 docker info 能通" >&2
  exit 1
}
[[ -f "$DOCKERFILE" ]] || { echo "缺少 Dockerfile：$DOCKERFILE" >&2; exit 1; }
for p in requirements.lock wheel kit overlay overlay_opt container_run.sh; do
  [[ -e "$CTX/$p" ]] || { echo "缺少 build_context/$p" >&2; exit 1; }
done

echo "[build] dockerfile=$DOCKERFILE"
echo "[build] context=$CTX"
echo "[build] tag=$TAG (base: $BASE_IMAGE, pip: $PIP_INDEX_URL)"
docker build -f "$DOCKERFILE" \
  --build-arg "BASE_IMAGE=$BASE_IMAGE" \
  --build-arg "PIP_INDEX_URL=$PIP_INDEX_URL" \
  -t "$TAG" "$CTX"
echo "[build] done: $TAG"
