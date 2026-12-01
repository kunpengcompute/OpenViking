# OpenViking 0.5.0 鲲鹏 950 POC 评测最佳实践

本文说明如何使用两套评测套件，在鲲鹏 950（aarch64）与 AMD（x86\_64）上完成 OpenViking 0.5.0 的 LoCoMo 容器化评测，包括部署、运行、判题、指标口径与报告位置。

## 1. 特性简介

`benchmark-scripts` 下有两套独立套件，流程一致，区别在构建架构与绑核方式：

| 目录     | 架构              | 用途                                    |
| ------ | --------------- | ------------------------------------- |
| `950/` | aarch64（鲲鹏 950） | 绑定 NUMA 节点跑 48T96G 规格，验证鲲鹏 950 读写路径优化 |
| `AMD/` | x86\_64         | 同规格基准对照，排除架构差异                        |

两套套件的容器内流程一致，共 7 步：

1. 生成配置
2. 启动服务并绑核（950 用 `numactl` 整节点绑定；AMD 在容器内用 `sched_setaffinity` 绑 node0 的 48 个 SMT）
3. 写入 LoCoMo sample0（19 个会话，带打点）
4. 检索遥测
5. 问答评测与判题（152 题；判题在同一步内自动执行）
6. 打点覆盖统计
7. 生成报告套件

两套套件统一使用 `run_all_opt4.sh` 作为评测入口（开启鲲鹏优化开关）。

## 2. 部署示例

### 2.1 鲲鹏 950（aarch64）套件

要求：鲲鹏 950、openEuler 24.03 LTS SP3、Docker（root 或 rootless）、python3、至少一个满足 48T96G 的空闲 NUMA 节点。首次构建需联网拉基础镜像与 pip 依赖（默认 `docker.1ms.run` 与华为云 pip 源，可在 `config/config.env` 改 `BASE_IMAGE` / `PIP_INDEX_URL`）。

```bash
cd benchmark-scripts/950
vi config/config.env        # 至少填写 6 个必填项
bash run_all_opt4.sh
```

全量入口会在正式评测前自动跑 1-session 冒烟，失败即中止；只想单独验证环境、不跑全量时：

```bash
SMOKE=1 bash run_all_opt4.sh
```

常用变量：

| 变量                 | 默认       | 说明                                  |
| ------------------ | -------- | ----------------------------------- |
| `SMOKE`            | `0`      | 为 `1` 时只跑冒烟并退出（1 个 session），不进入全量；全量默认也会自动冒烟 |
| `REBUILD`          | `0`      | 为 `1` 时强制重建镜像                       |
| `FORCE`            | `0`      | 为 `1` 时跳过运行中容器占用检查                  |

套件默认在满足 48T96G 规格（至少 48 CPU、96G 内存）的 NUMA 节点中自动挑选空闲内存最多的节点绑核，也可在 `config/config.env` 的 `OV_NUMA_NODE` 中指定；容器内未指定时默认 node3（CPU 144-191）。换绑核时改 `config/config.env` 里的节点，不要只改容器参数。

### 2.2 AMD（x86\_64）套件

要求：x86\_64、已进入 rootless docker 环境、python3、可访问 docker.io（构建时拉 `python:3.13-slim`）与内网 pip 源和模型服务。

```bash
cd benchmark-scripts/AMD
bash run_all_opt4.sh             # 开启优化（x86 上总开关被架构门控关闭，用于对照）

REBUILD=1 bash run_all_opt4.sh   # 强制重建镜像
```

配置文件为 `<包目录>/config/config.env`（模板在 `AMD/config/config.env.template`）：首次运行 `run_all_opt4.sh` 时若文件不存在，会从模板生成后退出，填完 6 个必填项再重新执行即可。缺项时 `run_all_opt4.sh` 会列出缺失项并退出。镜像由 `run_all_opt4.sh` 自动调用 `scripts/build_image.sh` 构建，无需单独执行构建命令。包自包含，运行树固定为 `<包目录>/runtime`。报告在 `<包目录>/runtime/reports/<运行目录名>/`，运行数据在 `<包目录>/runtime/runs/`。

AMD 套件的冒烟测试是自动执行的，不需要额外参数：`run_all_opt4.sh` 会在全量之前先启动一个只写入 1 个 session 的冒烟容器（`OV_SMOKE_SESSIONS=1`），校验通过并输出 `smoke passed, image validated` 后才进入全量；冒烟失败会直接中止。该轮记录在 `<包目录>/runtime/runs/smoke[_opt4]_<时间戳>/`，容器日志为其中的 `container.log`。

## 3. 如何配置

### 3.1 执行前准备（跑 `run_all_opt4.sh` 之前）

两套套件都是自包含目录，执行前只需四步。

**第 1 步：放置包目录。** 运行数据与报告都写到包内 `runtime/`，因此包目录必须可写，不要直接在只读的仓库路径里跑：

```bash
# 鲲鹏 950
mkdir -p /data/OV_TEST
cp -a benchmark-scripts/950 /data/OV_TEST/openviking-0.5.0-kunpeng950-kit
cd /data/OV_TEST/openviking-0.5.0-kunpeng950-kit

# AMD
mkdir -p /data/OV_TEST
cp -a benchmark-scripts/AMD /data/OV_TEST/openviking-0.5.0-x86_64-kit
cd /data/OV_TEST/openviking-0.5.0-x86_64-kit
```

**第 2 步：环境自检。**

| 检查项 | 950（aarch64） | AMD（x86\_64） |
| --- | --- | --- |
| 架构 | `uname -m` → `aarch64` | `uname -m` → `x86_64` |
| NUMA 节点 | `lscpu \| grep -i numa`、`cat /sys/devices/system/node/node*/cpulist` | `cat /sys/devices/system/node/node0/cpulist` → `0-23,192-215` |
| 容器运行 | `docker info` 能正常返回（root 或 rootless） | 同左，需已进入 rootless docker 环境 |
| 宿主 Python | `python3 --version`（≥3.10，只用标准库） | 同左 |
| 网络 | 首次构建能拉基础镜像与 pip 依赖；评测期能访问 LLM / Embedding | 同左 |
| 磁盘 | ≥10 GB（镜像 2~3 GB + 运行数据约 1 GB） | 同左 |

**第 3 步：准备配置文件。** 950 包内已带 `config/config.env`（默认值齐全），直接编辑 6 个必填项即可；AMD 首次执行时若 `config/config.env` 不存在，会从 `config/config.env.template` 复制生成并提示填写后退出，填完再执行。

**第 4 步：执行优化入口。**

```bash
bash run_all_opt4.sh
```

首次执行会自动构建优化镜像（需联网），之后复用已有镜像；凡改过 `build_context/`、Dockerfile 或升级了包，必须用 `REBUILD=1 bash run_all_opt4.sh` 强制重建，否则容器里仍是旧 runner。

### 3.2 必填配置

两套套件的配置文件（均为包内 `config/config.env`）必填项一致（6 项）：

| 变量                   | 说明              |
| -------------------- | --------------- |
| `LLM_BASE_URL`       | OpenAI 兼容对话模型地址 |
| `LLM_MODEL`          | 对话模型名           |
| `LLM_API_KEY`        | 对话模型密钥          |
| `EMBEDDING_BASE_URL` | Embedding 服务地址  |
| `EMBEDDING_MODEL`    | Embedding 模型名   |
| `EMBEDDING_API_KEY`  | Embedding 服务密钥，可与 `LLM_API_KEY` 相同，但须显式填写 |

`EMBEDDING_DIMENSION` 默认 `1024`、`EMBEDDING_INPUT` 默认 `multimodal`，须与实际模型一致；多模态 Embedding 使用 `multimodal`，纯文本模型改为 `text`。密钥不要提交到仓库或写入文档。

基础镜像与 pip 源仅 950 的 config 提供：`BASE_IMAGE` 默认 `docker.1ms.run/library/python:3.13-slim`、`PIP_INDEX_URL` 默认华为云源，均可在 `config/config.env` 修改。AMD 的基础镜像固定为 `python:3.13-slim`，需更换时改 `AMD/build_context/Dockerfile`；pip 源可用 `PIP_INDEX_URL=... bash run_all_opt4.sh` 临时覆盖。

以火山方舟（Ark）模型为例，完整的 `config/config.env` 可以写成（密钥留空，由部署方填写；AMD 同名项一致）：

```bash
# ---------- 必填：LLM / Embedding ----------
LLM_BASE_URL="https://ark.cn-beijing.volces.com/api/coding/v3"
LLM_API_KEY=""
LLM_MODEL="doubao-seed-2.1-lite"
EMBEDDING_BASE_URL="https://ark.cn-beijing.volces.com/api/coding/v3"
EMBEDDING_API_KEY=""
EMBEDDING_MODEL="doubao-embedding-vision"
EMBEDDING_DIMENSION="1024"
EMBEDDING_INPUT="multimodal"

# ---------- 规格与绑核（仅 950；AMD 无这三项，见 3.3）----------
OV_SPEC_LABEL="48T96G"     # 规格标签，只影响目录命名与报告标题
OV_MEMORY_GB="96"          # docker run --memory 的名义值
OV_NUMA_NODE=""            # 空=自动选空闲节点；也可填 "3" 固定

# ---------- 服务与并发（一般不动）----------
SERVICE_PORT="20666"
RUN_MODE="full"
SEARCH_CONCURRENCY="4"
QA_CONCURRENCY="8"
TOKEN_CONCURRENCY="4"
JUDGE_CONCURRENCY="8"
REQUEST_TIMEOUT="600"
USE_SYSTEM_PROXY="0"
OV_AGFS_TIMING="1"

# ---------- Docker / 构建源（仅 950 有 BASE_IMAGE、PIP_INDEX_URL）----------
DOCKER_SOCK=""
BASE_IMAGE="docker.1ms.run/library/python:3.13-slim"
PIP_INDEX_URL="https://repo.huaweicloud.com/repository/pypi/simple"

# ---------- 可选特性 ----------
OV_ENABLE_CACHEFS="0"
```

密钥只存在于该文件：构建镜像时不会被打包进镜像，运行时以只读方式挂载进容器。AMD 的 `config/config.env` 没有 `OV_SPEC_LABEL` / `OV_MEMORY_GB` / `OV_NUMA_NODE` / `BASE_IMAGE` / `PIP_INDEX_URL`，规格与绑核固化在脚本里（见 3.3），pip 源用 `PIP_INDEX_URL=... bash run_all_opt4.sh` 临时覆盖。

### 3.3 容器规格（48T96G）与绑核（NUMA）

**950：全部在 `config/config.env` 里。**

| 变量 | 默认 | 作用 |
| --- | --- | --- |
| `OV_SPEC_LABEL` | `48T96G` | 规格标签，只用于运行/报告目录命名与报告标题，不改变实际资源 |
| `OV_MEMORY_GB` | `96` | 传给 `docker run --memory` 的值，同时作为自动选节点时的内存门槛；rootless docker 没有 cgroup 内存控制器时是名义值，无硬上限，RSS 由宿主侧采样 |
| `OV_NUMA_NODE` | 空 | 空 = 自动挑选满足 48 CPU / 96G 且空闲内存最多的节点；填数字（如 `"3"`）固定该节点 |

绑核由容器内 `exec numactl --cpunodebind=N --membind=N` 完成（整个 runner 连同服务一起 re-exec），即**整节点 48 个逻辑核 + 同节点内存绑定**。换节点只改 `OV_NUMA_NODE`，不要只改 `docker run` 参数。

**AMD：不在 `config.env`，固化在 `AMD/scripts/ov_spec_compare.py`。**

```python
SPECS = ["96g"]          # 默认只跑 96G；可用 OV_SPECS=64g,96g 覆盖
CPUS = "0-23,192-215"    # NUMA node0 的 48 个 SMT 线程
NUMA_NODE = "0"
```

rootless daemon 的 Cgroup Driver 为 none，`--cpuset-cpus` 会被忽略，真正的绑核由容器内 `sched_setaffinity` 完成：绑 node0 的 48 个 SMT，**无内存绑定**。所以 AMD 的 `config/config.env` 里没有规格/绑核项，要换节点或 CPU 列表只能改这个脚本。

**校验绑核是否真的生效**：看运行目录的 `metrics/affinity.json`——`validated` 必须为 `true`；950 的 `runner_cpus` 应等于所绑节点的逻辑核列表，AMD 应为 48 个 CPU。只看 `docker inspect` 的 `CpusetCpus` 不算证据。

### 3.4 并发与资源

| 变量                   | 默认  | 说明         |
| -------------------- | --- | ---------- |
| `QA_CONCURRENCY`     | `8` | 全量问答并发     |
| `JUDGE_CONCURRENCY`  | `8` | 判题并发       |

并发调高会放大模型服务排队，时延绝对值变差，但本地阶段指标不受影响；对照测试时两轮必须使用同一组并发。

### 3.5 优化开关

优化版本入口已自动设置 `OPENVIKING_KUNPENG_OPT=1`。需要单项排查时，按套件分别修改启动参数（改配置文件不会传给容器）：

- 950：编辑 `run_all.sh` 中 `OV_OPT_ENV=1` 分支的 `-e`，把对应开关改为 `0`（该段已显式传入 `OPENVIKING_PROMPT_SCHEMA_CACHE`、`OPENVIKING_ACL_ENABLED_CACHE`、`OPENVIKING_READ_FAST_JSON` 及 TTL；`run_all_opt4.sh` 只是设置 `OV_OPT_ENV=1` 并 `exec run_all.sh`）；
- AMD：编辑 `AMD/build_context/Dockerfile.opt4` 的 `ENV`，再 `REBUILD=1 bash run_all_opt4.sh` 重建镜像。

```bash
OPENVIKING_PROMPT_SCHEMA_CACHE=0
OPENVIKING_ACL_ENABLED_CACHE=0
OPENVIKING_CONTENT_CACHE=0
OPENVIKING_READ_FAST_JSON=0
```

- 上述子开关只在总开关 `OPENVIKING_KUNPENG_OPT=1` 且架构为 aarch64 时生效；只设置子开关、不设总开关不会产生任何效果。
- **P0（读探测合并）没有独立开关**：它与 P2 共用同一条优化后的 `read_file` 分支，入口只判断总开关。即使设置 `OPENVIKING_CONTENT_CACHE=0`，P0 的「先读、空内容才补 `stat`」仍然生效；要恢复原生「先 `stat` 再读」只能关闭总开关。未单独设计开关的原因是 P0 不涉及缓存状态、没有 TTL/容量参数、也不会产生脏数据，总开关本身即可完成回滚，单独拆分支只会增加待测代码路径。
- TTL 与容量上限在模块导入时读取，修改后需要重启服务才会生效。
- 内容缓存为进程内缓存；未显式设置 `OPENVIKING_CONTENT_CACHE` 且 `workers > 1` 时会自动关闭，避免进程间读到旧内容（显式设置时以其为准）；本套件默认单 worker。
- 多 worker 需要共享缓存时，改用上游 CacheFS：`storage.agfs.cachefs.backend=cache` 并配置共享的 `cache.provider`（如 `redis`）。该能力已包含在 0.5.0 源码中（PR volcengine/OpenViking#2520）。

## 4. 如何做性能测试

### 4.0 执行流程概览

`bash run_all_opt4.sh`（950）是宿主机的五步编排，AMD 的 `run_all_opt4.sh` 是三阶段编排（opt4 为薄封装，复用同一份 `run_all.sh`），容器内再分步执行，不是单条 `docker run`：

1. **宿主机 `[1/5]`→`[5/5]`**：校验配置与 NUMA → 构建镜像（已存在则跳过，`REBUILD=1` 强制）→ 自动冒烟（1 个 session）→ `docker run` 启动全量容器 → `scripts/analyze.py` 汇总遥测 → `scripts/report_local_stages.py`、`scripts/report_ov050_full.py` 出报告；`SMOKE=1` 时只跑冒烟，跳过全量与报告。
2. **容器内（950）`[1/7]`→`[7/7]`**：生成 `ov.conf` → `numactl` 绑核启动服务并做健康检查 → 导入 61 个 commit（带打点）→ 152 题检索遥测 → 问答与判题（`run_eval.py` + `complete_missing_qa.py` + `token_savings.py` + `judge.py`）→ 打点覆盖统计 → 容器内报告套件（`agfs_report.py` + `build_reports.py`）。
3. **AMD** 同为容器内分步执行，但脚本只给问答、Token 对照、判题三段加了 `[10/13]`～`[12/13]` 标签（`13` 是历史总数，其余步骤不编号，不存在 `[13/13]`）。判题 `[12/13]` 之后容器内还会做记忆规模盘点、AGFS 汇总和 `build_reports.py` 单轮报告；容器退出后由 `run_all.sh` 的 `[3/3]` 统一分析遥测，并生成与 950 相同的两份报告（本地写入检索各阶段报告 + 容器绑核性能报告）。

每轮原始数据在 950 的 `runtime/runs/<规格>_<时间戳>_<pid>/`（挂载进容器 `/runs`）或 AMD 的 `<包目录>/runtime/runs/<规格>_<时间戳>/`，容器日志为运行目录下的 `container.log`（950 另有 `runtime/runs/container_<时间戳>.log`，AMD 编排日志为 `runtime/runs/ov_spec_compare.log`），最终报告在 950 的 `runtime/reports/<规格>_[opt4_]<时间戳>/` 或 AMD 的 `<包目录>/runtime/reports/<规格>_[opt4_]<时间戳>/`。某一步失败时会打印证据目录，宿主机侧先看容器日志与编排日志；脚本逐行说明见 `benchmark-scripts/950/脚本说明.md` 的 §7（总体流程，含宿主机五步与容器内 7 步）、§8.1（run_all.sh），AMD 侧见 `benchmark-scripts/AMD/脚本说明.md` 的 §7（总链路）、§8.5（容器内 runner）。

### 4.1 冒烟

两套套件的全量入口都会在正式评测前自动冒烟（1 个 session），失败即中止、不会启动全量容器：

- 950：`run_all.sh` 的 `[3/5]` 先启动冒烟容器，通过后输出 `smoke passed, image validated` 再进入全量；冒烟数据在 `runtime/runs/SMOKE_<时间戳>/`，日志 `runtime/runs/container_smoke_<时间戳>.log`。
- AMD：`run_all_opt4.sh` 调用 `scripts/ov_spec_compare.py` 自动执行，同时校验镜像内 runner 与绑核，日志出现 `smoke passed, image validated` 后进入全量。

只想单独验证环境、不跑全量时，950 可手动触发（AMD 无单独冒烟入口）：

```bash
# 950
SMOKE=1 bash run_all_opt4.sh
```

冒烟只写入 1 个 session，不跑问答、判题与报告，重点看：容器是否起来、数据是否导入。

### 4.2 全量

```bash
# 950（优化入口；同一份数据、同一组并发）
bash run_all_opt4.sh

# AMD（优化入口；x86 上总开关被架构门控关闭，作为同机对照）
bash run_all_opt4.sh
```

全量耗时由 LLM 主导（写入阶段单 commit 的 LLM 调用平均约 97.7 s，152 题问答也需要较长时间），中途不要重启容器或改动配置文件（两套均为包内 `config/config.env`）。

### 4.3 判题

两套套件使用同一份 LoCoMo 判分逻辑（`benchmark/locomo/openviking/judge.py`），并在流水线内自动执行：

- 950：`container_run.sh` 的 `[5/7]` 在问答与补漏之后调用，日志 `logs/judge.log`；
- AMD：`container_run.sh` 的 `[12/13]` 调用，日志 `logs/judge.log`；
- 判分模型与生成模型一致，取配置文件的 `LLM_BASE_URL` / `LLM_MODEL` / `LLM_API_KEY`（两套均为包内 `config/config.env`）；`judge.py` 不传 `temperature`（使用服务端默认值），提示词固定为源码内 `locomo_prompts.JUDGE_PROMPT`（lenient 版），并发由 `JUDGE_CONCURRENCY` 控制（默认 8）；
- 默认使用 LoCoMo lenient 提示词，需要更严格口径时加 `--strict-prompt`；
- 自动跳过 cat5 adversarial 行，只判 cat1\~cat4；
- 流水线内带 `--force` 重判全部，保证同一份数据多次运行口径一致；手动补判时去掉 `--force` 则只判 `result` 为空的行；
- 判分结果（`result`、`reasoning`）原地写回 `metrics/qa_results.csv`，`build_reports.py` 据此统计正确率。

判题失败时，950 只打印提示、不中断整轮，QA 数据仍保留；AMD 会直接报错退出（容器非零退出码），需处理后重跑。需要单独补判时用同一镜像重跑（`<run>` 换成 950 的 `runtime/runs/` 下的实际目录名）：

```bash
# 950（opt4 镜像）
docker run --rm --entrypoint bash \
  -v "$PWD/runtime/runs:/runs" -v "$PWD/config/config.env:/opt/ov/kit/config.env" \
  openviking50:bench-kit-opt4 -lc '
    set -a; source /opt/ov/kit/config.env; set +a
    cd /opt/ov/kit
    /usr/local/bin/python3 benchmark/locomo/openviking/judge.py \
      --input /runs/<run>/metrics/qa_results.csv \
      --base-url "$LLM_BASE_URL" --model "$LLM_MODEL" \
      --provider openai --parallel 8'
```

补判完成后重新执行一次 `harness/build_reports.py`，报告里的正确率才会刷新。

两套套件的顺序都是：问答（`run_eval.py`）→ 补漏（`complete_missing_qa.py`）→ Token 对照 → 判分（`judge.py`）→ 出报告。

### 4.4 准确率统计

按 cat1\~cat4 统计，总题数 152：

| 类别               | 题数 |
| ---------------- | -: |
| cat1 multi-hop   | 32 |
| cat2 temporal    | 37 |
| cat3 open-domain | 13 |
| cat4 single-hop  | 70 |

## 5. 指标口径与报告位置

### 5.1 写入本地 7 组

排除模型调用、上下文预取与批次窗口等待，逐项累加：

| 分组       | 说明                          |
| -------- | --------------------------- |
| 提交准备     | 上下文组装与参数准备                  |
| 归档摘要(本地) | 归档摘要分支本地耗时                  |
| 长期记忆准备   | schema/prompt 准备（含 P4 缓存命中） |
| 记忆抽取(本地) | 解析、校验、操作解析                  |
| 流式合并(本地) | 批次窗口内的合并执行                  |
| 长期记忆收尾   | 落盘、链接、向量入队                  |
| 关系与提交    | 关系维护与提交残差                   |

同时报告 `写入本地净值 = local − prefetch` 与 `写入 local`，前者剔除上下文预取，后者为总时延减模型耗时。

### 5.2 检索服务端 5 项

| 阶段         | 说明                  |
| ---------- | ------------------- |
| 查询准备       | 请求解析与参数准备           |
| 向量召回       | 向量检索                |
| 结果处理       | 过滤、重排前的候选处理         |
| 正文读取（AGFS） | AGFS 读正文（P0/P2 作用点） |
| 正文读取（服务处理） | 服务端读取处理             |

5 项合计不含客户端四项，也不含 `embed_query`；`检索本地 = 检索总时延 − embed_query`。

### 5.3 报告位置

鲲鹏 950 套件（`benchmark-scripts/950`）的报告分两处，宿主汇总在 `runtime/reports/`，容器原始报告在运行目录 `runtime/runs/`：

```text
runtime/reports/<规格>_[opt4_]<时间戳>/    # 宿主机 run_all[_opt4].sh 的 [4/5]、[5/5]
├── 本地写入检索各阶段报告.md             # 写入 7 组 + 检索 5 项，横向对比主看这份
├── OpenViking-0.5.0-容器绑核性能报告.md  # 绑核与端到端汇总
├── OpenViking_container-48T96G_时延报告.md  # 端到端时延
├── latency.json
├── write_stages.csv
└── search_stages.csv

runtime/runs/<规格>_<时间戳>_<pid>/reports/  # 容器内 build_reports.py 的 [7/7]
├── OpenViking写入阶段时延分析.md
├── OpenViking检索阶段时延分析.md
├── OpenViking性能分析报告.md            # 需 BUILD_REPORTS_FULL=1，「4. 回答质量」为准确率
├── OpenViking答题准确率.md              # 独立准确率报告：总览 + 分类 + 口径
└── 报告校验.json
```

AMD 套件（`benchmark-scripts/AMD`）与 950 相同：每轮一个 `runtime/reports/<规格>_<时间戳>[_opt4]/` 目录，报告全在目录内，`runtime/reports/.latest` 指向最近一次成功分析：

```text
runtime/reports/
└── 48T96g_<时间戳>/                                          # opt4 为 48T96g_opt4_<时间戳>
    ├── 本地写入检索各阶段报告.md                             # 写入 7 组 + 检索 5 项，横向对比主看这份
    ├── OpenViking-0.5.0-容器绑核性能报告.md                  # 完整性能报告
    ├── OpenViking_container-48T96G_时延报告.md               # 端到端时延
    ├── latency.json / write_stages.csv / search_stages.csv
    ├── reports/                                              # 运行目录镜像
    │   ├── OpenViking写入阶段时延分析.md
    │   ├── OpenViking检索阶段时延分析.md
    │   ├── OpenViking性能分析报告.md
    │   ├── OpenViking答题准确率.md
    │   └── 报告校验.json
    └── raw_metrics/                                          # 遥测与证据快照
```

准确率以独立报告 `OpenViking答题准确率.md` 为准（两套套件同名，均含总览、分类与口径说明）；950 的容器 `性能分析报告` 内也有一节，宿主 `时延报告` 与 AMD 的「容器绑核性能报告」不含准确率。

需要横向对比时，只看两套套件的「本地写入检索各阶段」报告即可；`时延报告` 里的总时延包含模型与网络，跨轮次不可直接比较。

## 6. 参考结果

48T96G 绑核环境（node7，CPU 336-383），61 个 commit、152 题：

| 指标（单 commit 平均，ms） | 本版本 |
| ---------------- | ---------------: |
| 写入总时延            |      108,722.492 |
| 写入本地净值（残差口径 = 总时延 − 模型并集 − 预取） | 198.511 |
| 写入本地净值 p50 / p95 | 50.172 / 792.367 |
| 写入本地时间（7 组累加口径） | 20.484 |
| 写入本地时间 p50 / p95 |  19.464 / 29.755 |
| 检索总时延            |          621.996 |
| 检索本地时延           |            2.439 |
| 检索服务端 5 项        |           36.926 |

表中数值均为单 commit 平均毫秒数。两种本地口径不能混用：残差口径（198.511）是总时延扣掉模型并集与预取后的残差，包含未单独打点的间隙；7 组累加口径（20.484）只统计已打点的本地阶段。横向对比统一用 7 组累加口径。

准确率 137/152 = 90.1%（cat1 30/32、cat2 34/37、cat3 13/13、cat4 60/70）。三轮绑核评测的本地口径稳定在写入 19.35\~20.73 ms、检索 2.10\~2.44 ms。

## 7. 常见问题

**Q：容器起不来或服务不健康怎么办？**

先看 `logs/service.log` 与 `docker ps -a`。常见原因是 `BASE_IMAGE` 架构不匹配（aarch64 套件必须用 arm64 镜像）、模型地址不可达、或同名容器占用（`FORCE=1` 清理后重跑）。

**Q：数据导入报错但流程继续了？**

导入日志在 950 的 `runtime/runs/.../logs/import.log` 或 AMD 的 `<包目录>/runtime/runs/.../logs/import.log`，成功清单是 `metrics/import_success.csv`，有失败时另有 `metrics/import_errors.log`。导入不完整会直接拉低准确率，必须在全量导入阶段确认 19 个 session 全部成功（冒烟只验证 1 个 session）。

**Q：判分结果大面积缺失？**

检查判分模型地址与密钥，以及 `JUDGE_CONCURRENCY` 是否过高导致限流。判分支持增量，修复后直接重跑判题命令即可，不会重复判已有 `result` 的行。

**Q：两轮总时延差很多，是不是优化回退了？**

先对比「本地写入检索各阶段」报告中的写入 7 组与检索 5 项。总时延受 LLM 排队影响可差几十秒，本地口径才是优化效果的可比指标。

**Q：为什么要和 AMD 套件一起跑？**

鲲鹏优化只在 aarch64 生效，AMD 上的 `run_all_opt4.sh` 实际走原生路径，用于确认同一套脚本、同一份数据在两个架构上的基线与判分口径一致，避免把脚本差异当成优化收益。

**Q：报告里的准确率与 LoCoMo 论文口径一致吗？**

一致使用 cat1~cat4 共 152 题，cat5 adversarial 不参与统计；判分为默认 lenient 提示词，加 `--strict-prompt` 会得到更严格的结果，两轮对比时必须使用同一口径。
