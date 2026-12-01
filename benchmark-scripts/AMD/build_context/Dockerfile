# OpenViking v0.5.0 benchmark image (x86_64, baseline overlay).
# Same delivery layout as 950/build_context/Dockerfile:
#   requirements.lock / wheel/ / kit/ / overlay/ / container_run.sh
# The build context is this directory itself (no host-side staging).
# Absolute paths inside the image stay fixed at /opt/ov-test/... so the
# container runner and overlay paths match without host-side relocation.
# No apt layer on purpose: rootless networking stalls on deb mirrors; health
# checks use python urllib and lscpu/ps are best-effort only.
FROM python:3.13-slim

# 依赖安装源（构建时联网 pip 安装用，可用 --build-arg 覆盖）
ARG PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple

COPY requirements.lock /opt/ov-test/requirements.lock
COPY wheel/ /opt/ov-test/wheel/
COPY overlay/ /opt/ov-test/overlay/
COPY kit/ /opt/ov-test/x86_test/kit
COPY container_run.sh /usr/local/bin/container_run.sh
RUN chmod +x /usr/local/bin/container_run.sh

# 联网建 venv 并安装依赖 + openviking 0.5.0 wheel（--no-deps）。
RUN python3 -m venv /opt/ov-test/x86_test/envs/sweep \
 && /opt/ov-test/x86_test/envs/sweep/bin/pip install --no-cache-dir \
        --index-url "${PIP_INDEX_URL}" \
        -r /opt/ov-test/requirements.lock \
 && /opt/ov-test/x86_test/envs/sweep/bin/pip install --no-cache-dir --no-deps \
        /opt/ov-test/wheel/openviking-*.whl

# Apply the instrumented overlay onto site-packages (same loop as
# _bisect/run_version.sh step [2/8]) and verify the imports the bisect used.
RUN /opt/ov-test/x86_test/envs/sweep/bin/python - <<'PY'
import shutil
from pathlib import Path
overlay = Path("/opt/ov-test/overlay/openviking")
site = Path("/opt/ov-test/x86_test/envs/sweep/lib/python3.13/site-packages")
target = site / "openviking"
count = 0
for path in sorted(overlay.rglob("*.py")):
    dest = target / path.relative_to(overlay)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    count += 1
print(f"overlaid {count} instrumented files")
PY
ENV PYTHONUNBUFFERED=1
RUN /opt/ov-test/x86_test/envs/sweep/bin/python -c "import openviking; print('openviking', openviking.__version__); import openviking.session.memory.streaming_memory_updater, openviking.session.session, openviking.session.memory.extract_loop, openviking.storage.collection_schemas, openviking.storage.viking_fs._semantic; print('import-ok')" \
    && mkdir -p /run_root
