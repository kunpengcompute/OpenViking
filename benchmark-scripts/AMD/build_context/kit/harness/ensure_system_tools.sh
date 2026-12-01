#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

set -Eeuo pipefail
missing=()
for tool in numactl cmake make; do
  command -v "$tool" >/dev/null || missing+=("$tool")
done
command -v gcc >/dev/null || missing+=(gcc)
if ! command -v g++ >/dev/null; then
  if command -v apt-get >/dev/null; then missing+=(g++); else missing+=(gcc-c++); fi
fi
if ((${#missing[@]})); then
  [[ "$EUID" == 0 ]] || { echo "安装系统依赖需要root" >&2; exit 1; }
  if command -v dnf >/dev/null; then
    dnf install -y "${missing[@]}"
  elif command -v yum >/dev/null; then
    yum install -y "${missing[@]}"
  elif command -v apt-get >/dev/null; then
    apt-get update
    apt-get install -y "${missing[@]}"
  else
    printf '缺少系统依赖：%s\n' "${missing[*]}" >&2
    exit 1
  fi
fi
