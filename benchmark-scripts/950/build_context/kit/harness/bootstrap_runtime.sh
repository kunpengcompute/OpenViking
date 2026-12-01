#!/usr/bin/env bash
# SPDX-License-Identifier: AGPL-3.0

set -Eeuo pipefail
umask 077

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
cd "$ROOT"
die() { printf '错误：%s\n' "$*" >&2; exit 1; }
[[ "$(uname -s)" == Linux ]] || die "需要 Linux"
# [[ "$EUID" == 0 ]] || die "请使用 root 运行"  # 本机系统工具齐全，允许普通用户运行（与旧kit实际成功路径一致）
for tool in curl tar sha256sum flock awk find sort make readlink; do
  command -v "$tool" >/dev/null || die "缺少系统工具 $tool，请先安装后重试"
done
[[ -f config.env ]] || die "缺少 config.env"
set -a
source config.env
source package.env
set +a
ARCH="$(uname -m)"
case "$ARCH" in
  x86_64) PLATFORM=amd ;;
  aarch64) PLATFORM=950 ;;
  *) die "不支持的架构 $ARCH" ;;
esac
[[ "$ARCH" == "$PACKAGE_ARCH" && "$PLATFORM" == "$PACKAGE_PLATFORM" ]] || die "包架构与当前机器不符"
[[ -f SHA256SUMS ]] || die "缺少 SHA256SUMS"
sha256sum --quiet -c SHA256SUMS || die "测试包完整性检查失败"
for path in native_0421.tar.gz cargo-config.toml "requirements-$PLATFORM.lock" harness/install_instrumentation.py; do
  [[ -s "$path" ]] || die "缺少 $path"
done
[[ -d source/openviking && -d source/openviking_cli && -d instrumentation ]] || die "缺少固定源码或性能打点"

mkdir -p .bootstrap .downloads .tmp .cargo
exec 9>.bootstrap/install.lock
flock -n 9 || die "同目录已有运行时部署任务"
BOOTSTRAP_LOG="$ROOT/.bootstrap/bootstrap-$(date +%Y%m%d_%H%M%S)-$$.log"
touch "$BOOTSTRAP_LOG"
chmod 600 "$BOOTSTRAP_LOG"
trap 'printf "运行时部署失败；日志：%s\n" "$BOOTSTRAP_LOG" >&2' ERR
run() { "$@" >>"$BOOTSTRAP_LOG" 2>&1; }
download() {
  local url="$1" destination="$2"
  local attempt
  for attempt in 1 2 3; do
    if run curl --http1.1 --fail --location --connect-timeout 30 --max-time 900 "$url" -o "$destination.part"; then
      mv "$destination.part" "$destination"
      return
    fi
    sleep 2
  done
  return 1
}
bootstrap_asset() {
  local name="$1" url="$2" checksum="$3" destination="$ROOT/.downloads/$1"
  if [[ -s "$ROOT/assets/bootstrap/$ARCH/$name" ]]; then
    destination="$ROOT/assets/bootstrap/$ARCH/$name"
  elif [[ ! -s "$destination" ]]; then
    download "$url" "$destination" || return 1
  fi
  printf '%s  %s\n' "$checksum" "$destination" | sha256sum --quiet -c - || return 1
  printf '%s\n' "$destination"
}

export BUILD_JOBS="${BUILD_JOBS:-8}"
[[ "$BUILD_JOBS" =~ ^[1-9][0-9]*$ ]] || die "BUILD_JOBS 必须为正整数"
export PIP_INDEX_URL="${PIP_INDEX_URL:-https://repo.huaweicloud.com/repository/pypi/simple}"
export PIP_DEFAULT_TIMEOUT=120 PIP_DISABLE_PIP_VERSION_CHECK=1
export PIP_CACHE_DIR="$ROOT/.pip-cache" UV_CACHE_DIR="$ROOT/.uv-cache" TMPDIR="$ROOT/.tmp"
export UV_PYTHON_INSTALL_DIR="$ROOT/.python" UV_DEFAULT_INDEX="$PIP_INDEX_URL"
export RUSTUP_HOME="$ROOT/.rustup" CARGO_HOME="$ROOT/.cargo"
export RUSTUP_DIST_SERVER="${RUSTUP_DIST_SERVER:-https://rsproxy.cn}"
export RUSTUP_UPDATE_ROOT="${RUSTUP_UPDATE_ROOT:-https://rsproxy.cn/rustup}"
export TSLP_OFFLINE=1 CMAKE_BUILD_PARALLEL_LEVEL="$BUILD_JOBS" CARGO_BUILD_JOBS="$BUILD_JOBS"
export PATH="$ROOT/.cargo/bin:$PATH"

if [[ -z "${CC:-}" ]]; then
  for compiler in /usr/local/gcc-12.3.0/bin/gcc /opt/rh/gcc-toolset-12/root/usr/bin/gcc; do
    if [[ -x "$compiler" ]]; then
      export CC="$compiler" CXX="$(dirname "$compiler")/g++"
      break
    fi
  done
fi
export CC="${CC:-gcc}" CXX="${CXX:-g++}"
command -v "$CC" >/dev/null || die "找不到 C 编译器；通过 CC 配置已有 GCC 路径"
command -v "$CXX" >/dev/null || die "找不到 C++ 编译器；通过 CXX 配置已有 G++ 路径"
CC="$(command -v "$CC")" CXX="$(command -v "$CXX")"
COMPILER_ROOT="$(cd "$(dirname "$CC")/.." && pwd -P)"
COMPILER_LIB=""
if [[ "$COMPILER_ROOT" != /usr && -d "$COMPILER_ROOT/lib64" ]]; then
  COMPILER_LIB="$COMPILER_ROOT/lib64"
  export LD_LIBRARY_PATH="$COMPILER_LIB${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
if ! printf '#include <filesystem>\nint main(){return std::filesystem::path(".").empty();}\n' | \
    "$CXX" -std=c++17 -x c++ - -o "$ROOT/.tmp/compiler-smoke" >>"$BOOTSTRAP_LOG" 2>&1; then
  die "当前 C++ 编译器不支持 filesystem；请在 config.env 设置 CC/CXX 为可用 GCC 12 路径"
fi
run "$ROOT/.tmp/compiler-smoke"

FINGERPRINT="$({
  sha256sum SHA256SUMS
  printf '%s\n' "$ARCH" "$ROOT" "${PYTHON_BIN:-managed-3.13.12-20260325}" "$CC" "$CXX" "${CFLAGS:-}" "${CXXFLAGS:-}" "${RUSTFLAGS:-}"
  "$CC" --version
} | sha256sum | awk '{print $1}')"
if [[ -x .runtime/bin/python && -f .runtime/runtime_manifest.json ]]; then
  if run .runtime/bin/python harness/runtime_audit.py verify "$ROOT" "$FINGERPRINT"; then
    printf '运行时校验通过：Python 3.13.12 / OpenViking 0.4.21 / %s\n' "$PLATFORM"
    exit 0
  fi
fi

printf '准备 Python 3.13.12 与固定依赖（首次需要下载、编译）\n'
UV_VERSION=0.12.12
UV="$ROOT/.bootstrap/uv-$UV_VERSION-$ARCH/uv"
# Official release checksums: uv 0.12.12 *.sha256 and PBS 20260325 SHA256SUMS.
case "$ARCH" in
  x86_64)
    UV_SHA=ab9b309d4586403f024e100abaceb396616e178a553e2500c36087d180f09509
    PYTHON_SHA=ad178e36a84de3f845885d0ace5ca6f87fa9502d1f0cf53ba3dd42194277d42e ;;
  aarch64)
    UV_SHA=fe08db50cc1b56cd1da7801065ed1103d27ed3f9571cd122386cfc7faf1b8df5
    PYTHON_SHA=3fcd5066d698c16bb2735b1a18aee9e68497618e115dfe8606b2563428711d1e ;;
esac
UV_ARCHIVE="$(bootstrap_asset "uv-$UV_VERSION-$ARCH.tar.gz" "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$ARCH-unknown-linux-gnu.tar.gz" "$UV_SHA")" || die "uv 下载或校验失败"
mkdir -p "$(dirname "$UV")"
run tar -xzf "$UV_ARCHIVE" --strip-components=1 -C "$(dirname "$UV")"
[[ "$("$UV" --version)" == "uv $UV_VERSION"* ]] || die "uv 版本不符"
if [[ -n "${PYTHON_BIN:-}" ]]; then
  PYTHON_BIN="$(command -v "$PYTHON_BIN")" || die "找不到 PYTHON_BIN"
else
  PYTHON_ARCHIVE="$(bootstrap_asset "cpython-3.13.12-20260325-$ARCH.tar.gz" "https://github.com/astral-sh/python-build-standalone/releases/download/20260325/cpython-3.13.12%2B20260325-$ARCH-unknown-linux-gnu-install_only_stripped.tar.gz" "$PYTHON_SHA")" || die "Python 下载或校验失败"
  mkdir -p .python
  run tar -xzf "$PYTHON_ARCHIVE" -C .python
  PYTHON_BIN="$ROOT/.python/python/bin/python3.13"
fi
[[ "$("$PYTHON_BIN" -c 'import platform; print(platform.python_version())')" == 3.13.12 ]] || die "PYTHON_BIN 必须为 Python 3.13.12"
if [[ -e .runtime ]]; then
  mv "$ROOT/.runtime" "$ROOT/.runtime.previous.$(date +%Y%m%d_%H%M%S).$$"
fi
run "$UV" venv --python "$PYTHON_BIN" --seed "$ROOT/.runtime"
export PATH="$ROOT/.runtime/bin:$PATH"
PY="$ROOT/.runtime/bin/python"
ln -s "../.bootstrap/$(basename "$BOOTSTRAP_LOG")" .runtime/bootstrap.log
if [[ -n "$COMPILER_LIB" ]]; then
  printf 'export LD_LIBRARY_PATH=%q${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}\n' "$COMPILER_LIB" > .runtime/runtime.env
else
  printf '# Runtime uses the system library search path.\n' > .runtime/runtime.env
fi

if [[ ! -x .cargo/bin/rustup ]]; then
  download https://rsproxy.cn/rustup-init.sh "$ROOT/.downloads/rustup-init.sh"
  run bash "$ROOT/.downloads/rustup-init.sh" -y --no-modify-path --profile minimal --default-toolchain 1.91.1
else
  run rustup toolchain install 1.91.1 --profile minimal
fi
export RUSTUP_TOOLCHAIN=1.91.1
[[ "$(rustc --version)" == "rustc 1.91.1 "* ]] || die "Rust 版本不符"
cp cargo-config.toml .cargo/config.toml
mapfile -t BUILD_REQUIREMENTS < <(awk -F'==' '$1 == "maturin" || $1 == "packaging" {print}' "requirements-$PLATFORM.lock")
[[ "${#BUILD_REQUIREMENTS[@]}" == 2 ]] || die "依赖锁缺少 maturin 或 packaging 构建工具"
run "$PY" -m pip install --no-deps "${BUILD_REQUIREMENTS[@]}"
run "$PY" -m pip install --no-deps --find-links "$ROOT/assets/openviking" openviking==0.4.21
run "$PY" -m pip install --no-deps -r "requirements-$PLATFORM.lock"
run env PYTHONPATH="$ROOT" "$PY" harness/install_instrumentation.py

printf '构建固定源码 ragfs 原生组件\n'
NATIVE_HASH="$(sha256sum native_0421.tar.gz | awk '{print $1}')"
if [[ -d .native-source && "$(cat .native-source/.archive_sha256 2>/dev/null || true)" != "$NATIVE_HASH" ]]; then
  mv "$ROOT/.native-source" "$ROOT/.native-source.previous.$(date +%Y%m%d_%H%M%S).$$"
fi
mkdir -p .native-source
run tar -xzf native_0421.tar.gz -C .native-source
printf '%s\n' "$NATIVE_HASH" > .native-source/.archive_sha256
(cd .native-source && cargo build --release --locked -p ragfs-python) >>"$BOOTSTRAP_LOG" 2>&1
SITE="$($PY -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')"
cp .native-source/target/release/libragfs_python.so "$SITE/openviking/lib/ragfs_python.abi3.so"
run "$PY" harness/runtime_audit.py record "$ROOT" "$FINGERPRINT"
printf '运行时就绪：Python 3.13.12 / OpenViking 0.4.21 / Rust 1.91.1\n'
