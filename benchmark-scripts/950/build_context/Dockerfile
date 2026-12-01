# OpenViking v0.5.0 容器化绑核评测包（aarch64，鲲鹏 950 等同类机型）
#
# 镜像内容（依赖联网安装，构建时需可访问 pip 源）：
#   - requirements.lock = Python 3.13 第三方依赖清单（name==version，构建时 pip 联网安装）
#   - wheel/     = openviking 0.5.0 aarch64 wheel（--no-deps 安装）
#   - overlay/   = 带性能打点的 openviking 源码（覆盖到安装目录上）
#   - kit/       = 测试 harness + benchmark + LoCoMo 数据（config.env 为占位模板，
#                  运行时由 run_all.sh 把包根目录的用户 config.env 挂载覆盖）
#
# 绑核方式：容器内 numactl --cpunodebind --membind（须 --security-opt
# seccomp=unconfined，默认 seccomp 拦截 set_mempolicy/mbind）。
# 内存上限在无 cgroup 内存控制器的 rootless docker 上为名义值。
#
# redis-server 为 CacheFS 特性（PR #2520）的可选组件：装不上不影响主流程
# （OV_ENABLE_CACHEFS 保持 0 即可）。
# 正式评测建议把基础镜像固定到 digest（python:3.13-slim@sha256:...），
# 避免上游标签漂移；此处默认保留可替换的镜像源，便于内网环境换源。
ARG BASE_IMAGE=docker.1ms.run/library/python:3.13-slim
FROM ${BASE_IMAGE}

# 依赖安装源（构建时联网 pip 安装用，可用 --build-arg 覆盖）
ARG PIP_INDEX_URL=https://repo.huaweicloud.com/repository/pypi/simple

# numactl 为绑核必需依赖，装不上直接失败；redis-server 为可选组件，装不上仅告警。
RUN (sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list /etc/apt/sources.list.d/*.sources 2>/dev/null || true) \
 && apt-get update \
 && apt-get install -y --no-install-recommends numactl \
 && (apt-get install -y --no-install-recommends redis-server \
     || echo "[warn] redis-server 安装失败（无外网或镜像源不可达），CacheFS 特性不可用，主流程不受影响") \
 && rm -rf /var/lib/apt/lists/*

COPY requirements.lock /opt/ov/requirements.lock
COPY wheel/ /opt/ov/wheel/
COPY overlay/ /opt/ov/overlay/

RUN pip install --no-cache-dir \
        --index-url "${PIP_INDEX_URL}" \
        --target /opt/ov/site-packages -r /opt/ov/requirements.lock \
 && pip install --no-cache-dir --no-deps --target /opt/ov/site-packages \
        /opt/ov/wheel/openviking-0.5.0-cp310-abi3-manylinux_2_31_aarch64.whl \
 && cp -a /opt/ov/overlay/openviking/. /opt/ov/site-packages/openviking/ \
 && python3 -c "import sys; sys.path.insert(0, '/opt/ov/site-packages'); \
import openviking; print('openviking', openviking.__version__); \
import openviking.session.memory.streaming_memory_updater, \
       openviking.session.session, \
       openviking.session.memory.extract_loop, \
       openviking.storage.collection_schemas, \
       openviking.storage.viking_fs._semantic; print('import-ok')"

COPY kit/ /opt/ov/kit/
COPY container_run.sh /opt/ov/container_run.sh
RUN chmod +x /opt/ov/container_run.sh \
 && sed -i 's|#!/usr/bin/env python3|#!/usr/local/bin/python3|' \
        /opt/ov/site-packages/bin/* 2>/dev/null || true

ENV PYTHONPATH=/opt/ov/site-packages \
    PYTHONUNBUFFERED=1 \
    ROOT=/opt/ov/kit

WORKDIR /opt/ov/kit
ENTRYPOINT ["/opt/ov/container_run.sh"]
