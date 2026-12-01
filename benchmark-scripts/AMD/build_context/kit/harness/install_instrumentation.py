# SPDX-License-Identifier: AGPL-3.0

import importlib.util
import shutil
from pathlib import Path

root = Path(__file__).resolve().parents[1]
spec = importlib.util.find_spec("openviking")
if spec is None or not spec.submodule_search_locations:
    raise SystemExit("未找到OpenViking运行组件安装目录")
target = Path(next(iter(spec.submodule_search_locations)))
site_packages = target.parent
for package_name in ("openviking", "openviking_cli"):
    source_package = root / "source" / package_name
    target_package = site_packages / package_name
    if not target_package.exists():
        raise SystemExit(f"缺少安装目标：{target_package}")
    shutil.copytree(source_package, target_package, dirs_exist_ok=True)

instrumentation = root / "instrumentation"
for path in instrumentation.rglob("*.py"):
    relative = path.relative_to(instrumentation)
    destination = target / relative
    if not destination.exists():
        raise SystemExit(f"OpenViking版本不匹配，目标文件不存在：{relative}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, destination)
print(f"固定源码与性能打点已安装：{target}")
