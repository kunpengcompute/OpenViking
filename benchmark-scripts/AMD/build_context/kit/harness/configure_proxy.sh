#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

if [[ -n "${BENCH_PROXY_URL:-}" ]]; then
  export USE_SYSTEM_PROXY=1
  export http_proxy="$BENCH_PROXY_URL" https_proxy="$BENCH_PROXY_URL"
  export HTTP_PROXY="$BENCH_PROXY_URL" HTTPS_PROXY="$BENCH_PROXY_URL"
  export no_proxy="localhost,127.0.0.1,::1" NO_PROXY="localhost,127.0.0.1,::1"
fi
