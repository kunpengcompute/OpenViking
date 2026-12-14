# OpenViking v0.4.1部署指南

本文说明OpenViking（以下简称 OV） v0.4.1服务及DeepAgents接入所需运行环境的部署方法，通过单个容器安装OV服务、HTTP SDK和接入依赖。SDK初始化、Middleware配置及Agent调用详见 [Quick Start](quick_start.md)。

## 环境与配套

- 运行平台：鲲鹏920B 7282C（ARM64），openEuler 24.03 LTS SP3。
- OV服务起配：1个物理核、2 GiB内存、20 GiB本地SSD持久化空间。
- 镜像构建建议：4个物理核、8 GiB内存、30 GiB可用空间。构建过程使用C/C++、Rust和Python工具链。
- 网络：部署环境可访问源码、镜像及软件包源；运行环境可访问配套的生成模型与Embedding服务。
- 软件：宿主机Docker Engine、Git、Python 3.10+；容器内Python 3.11、Rust 1.91.1。交付源码的 `pyproject.toml` 在 `[project.optional-dependencies]` 下定义了名为 `deepagents` 的可选依赖组，包含DeepAgents、LangChain、LangGraph和SQLite checkpoint支持。
- 认证：OV使用 `trusted`，应用校验account、user和actor peer后，通过每次请求携带身份标识。

**OV 容器扩容建议**

| 资源 | 建议扩容条件 | 首次扩容规格 |
|---|---|---|
| CPU | 最近15分钟的平均用量达到容器CPU配额的80% | 由1个物理核增至2个物理核 |
| 内存 | 最近15分钟的平均用量达到容器内存上限的80%（起配约1.6 GiB），或容器因内存不足被终止 | 由2 GiB增至4 GiB |
| 持久化存储 | `/data` 所在存储的用量达到分配容量的70%（起配约 14 GiB） | 由20 GiB增至40 GiB本地SSD空间 |

构建镜像需要 BuildKit 和 Buildx 插件，建议使用 Docker Engine 23.0 及以上版本。已有 Docker 环境请执行 `docker version` 核对客户端和服务端版本，避免重复安装容器引擎。

在 openEuler 24.03 LTS SP3（aarch64）上首次安装 Docker 时，使用 `moby` 包安装客户端和服务端。若找不到该包，请检查是否已启用 `everything` 和 `update` 软件仓库。

```bash
dnf info moby.aarch64
sudo dnf install -y moby git python3 curl ca-certificates
sudo systemctl enable --now docker
sudo groupadd -f docker
sudo usermod -aG docker "$USER"
```

重新登录使用户组设置生效。执行 `docker buildx version` 检查插件。若未安装，请从 [Buildx v0.17.1 发布页](https://github.com/docker/buildx/releases/tag/v0.17.1) 下载 `buildx-v0.17.1.linux-arm64` 和 `checksums.txt`，使用构建镜像的账号在下载目录中执行以下命令。

```bash
grep -E ' [* ]buildx-v0[.]17[.]1[.]linux-arm64$' checksums.txt | sha256sum -c - &&
  install -Dm755 buildx-v0.17.1.linux-arm64 "${DOCKER_CONFIG:-$HOME/.docker}/cli-plugins/docker-buildx"
```

使用当前用户执行以下检查：

```bash
systemctl is-active docker
id -nG
docker info --format 'Server={{.ServerVersion}} Arch={{.Architecture}} OS={{.OSType}}'
docker buildx version
docker run --rm openeuler/openeuler:24.03-lts-sp3 uname -m
```

确认结果：

1. `systemctl` 输出 `active`，表示 Docker 服务运行正常。
2. `id -nG` 输出包含 `docker`，表示当前登录会话已加载 Docker 用户组。
3. `docker info` 输出服务端版本、`Arch=aarch64`（或 `arm64`）及 `OS=linux`，表示当前用户可以访问 Docker 服务。
4. `docker buildx version` 输出插件版本号。
5. 容器命令输出 `aarch64` 且正常退出，表示基础镜像可获取、容器可正常运行。首次执行时会拉取该镜像。

## 拉取开源基线并应用补丁

从GitHub官方仓库拉取OpenViking `v0.4.1` 基线，从GitCode交付仓库获取补丁、管理脚本和文档：

```bash
git clone --depth 1 --branch v0.4.1 \
  https://github.com/volcengine/OpenViking.git openviking-upstream
git clone --branch master \
  https://gitcode.com/boostkit/OpenViking.git openviking-delivery
cd openviking-delivery
```

校验补丁及其在开源基线上的适用性。`--source-tree` 指定刚克隆的开源基线仓库。

```bash
python3 patches/OpenViking_V0.4.1/patch_manager.py verify \
  --source-tree ../openviking-upstream
```

以下为校验成功时的输出。

```text
[full-default] git apply --index --check feature/0001-openviking-context-integration.patch
[full-default] git apply --index feature/0001-openviking-context-integration.patch
[full-default] source tree: ab0021592c8c31a94baaef76dc1f201a0255eeff
Verified release integrity and all source profiles
```

最后一行表示交付文件校验通过，且清单中的所有补丁配置均已在开源基线上试应用成功。

校验通过后，以该基线创建源码目录并应用补丁。

```bash
python3 patches/OpenViking_V0.4.1/prepare_source.py \
  --source-tree ../openviking-upstream \
  --feature-set full-default --output-dir ../openviking-source
cd ../openviking-source
```

`--feature-set full-default` 选择清单中的完整补丁组合，也是默认值。`--output-dir` 指定重建源码的目录，相对路径以当前目录为起点，目标目录须尚不存在。

后续构建命令均在 `openviking-source` 目录执行。

## 构建 OV 镜像

补丁源码包含 `Dockerfile.ov` 和配套的 `Dockerfile.ov.dockerignore`。在源码目录执行：

```bash
DOCKER_BUILDKIT=1 docker build -f Dockerfile.ov -t openviking-context:0.4.1 .
```

`Dockerfile.ov` 中的 `.[deepagents]` 表示安装当前目录的 OpenViking 源码，以及 `pyproject.toml` 中 `deepagents` 可选依赖组声明的第三方包。`langchain-openai` 和 `python-dotenv` 分别用于Quick Start的模型调用和环境文件加载。镜像因此包含OV服务、HTTP SDK及完整的DeepAgents接入运行依赖；构建阶段同时检查RAGFS与VectorDB原生扩展。

## 配置模型、认证和持久化

`OV_HOME` 是宿主机上的运行目录，建议使用绝对路径。`config` 保存配置和凭据，`data` 保存需要跨容器重建保留的OV数据。后续启动服务和运行Quick Start时使用同一个 `OV_HOME`。

```bash
export OV_HOME="$HOME/openviking-runtime"
mkdir -p "$OV_HOME/config" "$OV_HOME/data"
chmod 700 "$OV_HOME/config"
```

创建 `$OV_HOME/config/runtime.env`，填写部署环境提供的模型名称、地址和凭据：

```dotenv
OV_SERVICE_KEY=填写服务凭据
OV_LLM_API_BASE=填写生成模型的OpenAI兼容接口地址
OV_LLM_MODEL=填写生成模型名称
OV_LLM_API_KEY=填写生成模型凭据
OV_EMBEDDING_API_BASE=填写Embedding接口地址
OV_EMBEDDING_MODEL=填写Embedding模型名称
OV_EMBEDDING_API_KEY=填写Embedding凭据
```

| 变量 | 含义及填写方式 |
|---|---|
| `OV_SERVICE_KEY` | 应用调用OV Server的服务密钥。生成一段随机值并写入，Quick Start的SDK使用相同值。 |
| `OV_LLM_API_BASE` | OV用于生成摘要和提取记忆的模型API基础地址，填网关提供的OpenAI兼容Base URL，如 `https://llm.example.com/v1`。 |
| `OV_LLM_MODEL`、`OV_LLM_API_KEY` | 填该网关识别的模型名或接入点ID，以及调用该模型的API Key。 |
| `OV_EMBEDDING_API_BASE` | Embedding API基础地址。本文用火山方舟示例，如 `https://ark.cn-beijing.volces.com/api/v3`。 |
| `OV_EMBEDDING_MODEL`、`OV_EMBEDDING_API_KEY` | 填上述地址对应的Embedding模型名或接入点ID，以及调用该模型的API Key。 |

创建 `$OV_HOME/config/ov.conf`：

```json
{
  "server": {
    "host": "0.0.0.0",
    "port": 1933,
    "auth_mode": "trusted",
    "root_api_key": "$OV_SERVICE_KEY"
  },
  "storage": {
    "workspace": "/data",
    "agfs": {"backend": "local"},
    "vectordb": {"backend": "local"}
  },
  "vlm": {
    "provider": "openai",
    "api_base": "$OV_LLM_API_BASE",
    "model": "$OV_LLM_MODEL",
    "api_key": "$OV_LLM_API_KEY"
  },
  "embedding": {
    "dense": {
      "provider": "volcengine",
      "api_base": "$OV_EMBEDDING_API_BASE",
      "model": "$OV_EMBEDDING_MODEL",
      "api_key": "$OV_EMBEDDING_API_KEY",
      "dimension": 1024,
      "input": "multimodal"
    }
  }
}
```

| 配置项 | 含义及填写方式 |
|---|---|
| `server.host`、`server.port` | 容器内监听地址和端口。容器部署使用 `0.0.0.0`，端口示例为 `1933`，与 `docker run -p` 右侧的容器端口对应。 |
| `server.auth_mode`、`server.root_api_key` | 本文使用 `trusted`，由应用确认并随请求传递身份，OV用 `root_api_key` 校验服务密钥。保留 `root_api_key` 对 `OV_SERVICE_KEY` 的引用。 |
| `storage.workspace` | 容器内数据根目录，填 `/data`，与 `docker run -v` 的数据挂载目标一致。 |
| `storage.agfs.backend`、`storage.vectordb.backend` | 文件存储和向量索引的后端。单容器部署都填 `local`。 |
| `vlm.provider` | OV摘要与记忆提取使用的模型接口类型。按本文的 OpenAI 兼容接口填写 `openai`，地址、模型和凭据从 `OV_LLM_*` 读取。应用对话模型可以单独配置。 |
| `embedding.dense.provider` | 稠密向量模型的接口类型。本文的火山方舟接口填 `volcengine`，地址、模型和凭据从 `OV_EMBEDDING_*` 读取。 |
| `embedding.dense.dimension`、`embedding.dense.input` | `dimension` 是单条向量的元素个数，按模型实际输出填写，示例为 `1024`。`input` 按接入点能力填 `multimodal` 或 `text`，分别对应多模态和纯文本接口。 |

```bash
chmod 600 "$OV_HOME/config/runtime.env" "$OV_HOME/config/ov.conf"
```

OV加载配置时将环境变量展开到JSON。模型凭据由容器运行时注入；配置目录只读挂载，消息、归档、工具原文和索引写入数据目录。

## 启动与健康检查

```bash
docker run -d --name openviking-context --restart unless-stopped \
  --memory=2g --cpus=2 \
  --user "$(id -u):$(id -g)" \
  -p 127.0.0.1:1933:1933 \
  --env-file "$OV_HOME/config/runtime.env" \
  -v "$OV_HOME/config:/config:ro" \
  -v "$OV_HOME/data:/data" \
  openviking-context:0.4.1
curl --fail --silent --show-error http://127.0.0.1:1933/health
curl --fail --silent --show-error http://127.0.0.1:1933/ready
docker logs --tail 100 openviking-context
```

容器启动后建议预留 **120 秒**完成初始化，每隔约 **5 秒**检查一次。两个接口均返回HTTP 200，且 `/health` 的 `status` 为 `ok`、`healthy` 为 `true`，`/ready` 的 `status` 为 `ready` 时，即可确认启动成功。

`/ready` 返回 HTTP 503 时，执行 `curl -sS http://127.0.0.1:1933/ready` 查看响应体，结合容器日志排查。

- 若 `reason` 为 `initializing`，服务仍在初始化。按上述间隔重试，超过 120 秒仍未就绪时，检查启动日志中的错误。
- 若响应包含 `checks`，请检查各组件及其子项。状态为 `ok`、`not_configured` 或 `not_supported` 的检查项不会导致 503。若 `checks.embedding` 提示超时或连接失败，请核对 `OV_EMBEDDING_API_BASE`，并检查容器能否访问该地址。

| 启动参数 | 含义及填写方式 |
|---|---|
| `--memory=2g`、`--cpus=2` | 分别限制为2 GiB内存和2个逻辑CPU的时间配额。按物理核分配时，用 `lscpu -e=CPU,CORE,SOCKET` 选出同一物理核的逻辑CPU，并通过 `--cpuset-cpus` 指定列表。 |
| `--user` | 使用宿主机当前用户的UID和GID运行，确保该用户可读取配置、写入数据目录。 |
| `-p 127.0.0.1:1933:1933` | 依次为宿主机发布地址、宿主机端口和容器端口。跨主机访问时将发布地址改为应用可达的局域网地址，并通过网络访问控制和HTTPS入口提供服务。应用的 `OV_URL` 使用宿主机发布地址和端口。 |
| `--env-file`、`-v` | 从宿主机的 `runtime.env` 注入变量，将 `config` 只读挂载至 `/config`，将可写数据目录挂载至 `/data`。 |

`/health` 验证进程存活，`/ready` 验证基础组件就绪；模型访问、写入、提交和召回由Quick Start验证。

## 术语表

| 术语 | 说明 |
|---|---|
| AGFS | Aggregated File System，OpenViking 读写会话、记忆和工具原文所用的文件系统接口。本文通过 `storage.agfs.backend` 选择本地存储。 |
| RAGFS | AGFS 的Rust实现，作为原生扩展随OV镜像安装。 |
| VectorDB | OpenViking的向量数据库，保存向量并建立索引，支持按相似度检索记忆。本文通过 `storage.vectordb.backend` 启用容器内的本地引擎。 |
| Embedding | 内容的向量表示。Embedding服务将文本等内容编码成向量，配置的向量维度须与模型输出一致。 |

## 修订记录

|文档版本| 发布日期   | 修改说明         |
|----------| ---------- | ---------------- |
|01| 2026-12-30 | 第一次正式发布。 |
