# SPDX-License-Identifier: AGPL-3.0

"""Check the installed runtime against the packaged source and dependency snapshot."""

import hashlib
import importlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import subprocess
import sys
from pathlib import Path


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def inspect(root):
    if sys.version_info[:3] != (3, 13, 12):
        raise RuntimeError("运行时 Python 必须为 3.13.12")
    arch = platform.machine()
    target_platform = {"x86_64": "amd", "aarch64": "950"}[arch]
    locked = {}
    for line in (root / f"requirements-{target_platform}.lock").read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            name, expected = line.split("==", 1)
            actual = importlib.metadata.version(name)
            if actual != expected:
                raise RuntimeError(f"依赖版本不一致：{name}={actual}，要求 {expected}")
            locked[name] = actual
    package = Path(importlib.util.find_spec("openviking").origin).parent
    expected_files = {}
    for name in ("openviking", "openviking_cli"):
        for path in (root / "source" / name).rglob("*"):
            if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".pyc":
                expected_files[package.parent / name / path.relative_to(root / "source" / name)] = (
                    path
                )
    for path in (root / "instrumentation").rglob("*.py"):
        expected_files[package / path.relative_to(root / "instrumentation")] = path
    for destination, source in expected_files.items():
        if not destination.is_file() or sha256(destination) != sha256(source):
            raise RuntimeError(f"运行时源码不一致：{destination.relative_to(package.parent)}")
    native = package / "lib" / "ragfs_python.abi3.so"
    artifact = root / ".native-source" / "target" / "release" / "libragfs_python.so"
    if not native.is_file() or not artifact.is_file() or sha256(native) != sha256(artifact):
        raise RuntimeError("ragfs 运行组件与本包构建产物不一致")
    importlib.import_module("openviking.lib.ragfs_python")
    return {
        "source_commit": "3fca2577520f00b7f580d85d4ac6ae42bb9ba6f1",
        "python": sys.version,
        "architecture": arch,
        "platform": platform.platform(),
        "locked_dependencies": locked,
        "source_file_count": len(expected_files),
        "native_sha256": sha256(native),
        "native_source_archive_sha256": sha256(root / "native_0421.tar.gz"),
        "package_manifest_sha256": sha256(root / "SHA256SUMS"),
    }


def main():
    action, root_name, fingerprint = sys.argv[1:]
    root = Path(root_name).resolve()
    runtime = root / ".runtime"
    destination = runtime / "runtime_manifest.json"
    previous = json.loads(destination.read_text()) if action == "verify" else None
    if previous and previous["fingerprint"] != fingerprint:
        raise RuntimeError("包或构建配置已更新")
    current = inspect(root)
    if previous:
        if previous["native_sha256"] != current["native_sha256"]:
            raise RuntimeError("运行组件摘要已变化")
        return
    current["fingerprint"] = fingerprint
    current["compiler"] = subprocess.check_output(
        [os.environ["CC"], "--version"], text=True
    ).splitlines()[0]
    current["rust"] = subprocess.check_output(["rustc", "+1.91.1", "--version"], text=True).strip()
    current["build_jobs"] = int(os.environ["BUILD_JOBS"])
    destination.write_text(json.dumps(current, ensure_ascii=False, indent=2) + "\n")
    (runtime / "native.sha256").write_text(
        current["native_sha256"] + "  openviking/lib/ragfs_python.abi3.so\n"
    )
    frozen = subprocess.check_output([sys.executable, "-m", "pip", "freeze"], text=True)
    (runtime / "pip_freeze.txt").write_text(frozen)


if __name__ == "__main__":
    main()
