# RAGFS缓存

RAGFS缓存是OpenViking的可选读缓存层，用于加速文件全量读取和目录读取。它只作为加速层，不作为事实数据源；数据仍以backend filesystem为准。

CachedFileSystem适用前提：

- 只有一个OpenViking/RAGFS进程写入同一cache namespace。
- 文件和目录变更都经过RAGFS。
- backend不被外部绕过RAGFS 直接修改。
- 缓存Provider的同一key写入或删除成功后，后续读取不会返回旧值。

这些前提只适用于读缓存层。QueueFS和PathLock也复用CacheRuntime，但有各自的一致性规则。

## 快速开始

首次配置仍建议先完成基础配置：

```bash
openviking-server init
openviking-server doctor
```

然后在 `~/.openviking/ov.conf` 中配置顶层 `cache` Provider，并在 `storage.agfs.cachefs` 选择 `backend=cache`：

```json
{
  "service_name": "openviking-server",
  "cache": {
    "provider": "redis",
    "params": {
      "mode": "standalone",
      "endpoints": ["redis://127.0.0.1:6379"],
      "pool_size": 32,
      "connect_timeout_ms": 1000,
      "command_timeout_ms": 1000,
      "default_ttl_seconds": 3600
    }
  },
  "storage": {
    "workspace": "./data",
    "agfs": {
      "backend": "local",
      "cachefs": {
        "backend": "cache",
        "max_file_size_bytes": 1048576,
        "bypass_prefixes": ["/queue", "/tmp"]
      },
      "pathlock": {
        "provider": "cache",
        "lock_expire_secs": 30.0
      }
    }
  }
}
```

启动Redis和OpenViking：

```bash
redis-server
```

在另一个终端启动OpenViking：

```bash
openviking-server --config ~/.openviking/ov.conf
```

如果配置文件在默认路径 `~/.openviking/ov.conf`，也可以直接运行：

```bash
openviking-server
```

先确认 `redis-cli ping` 返回 `PONG`，再在另一个终端执行 `curl -fsS http://127.0.0.1:1933/ready` 确认OpenViking就绪。Redis使用密码或非默认地址时，检查命令也应使用相同连接配置。

验证缓存命中时，在服务使用的配置中启用 `server.observability.metrics.enabled=true`，在同一运行环境安装 `prometheus_client` 后重启服务。选择一个已有、当前身份可读、不超过 `max_file_size_bytes` 且未被绕过的普通文件，用相同身份连续读取两次：

```bash
export OV_API_KEY='<当前用户的服务凭据>'
export CACHE_TEST_URI='<已有普通文件的viking URI>'
curl -fsS -H "X-API-Key: $OV_API_KEY" http://127.0.0.1:1933/metrics \
  | grep '^openviking_ragfs_cache_requests_total'
for i in 1 2; do
  curl -fsS -G http://127.0.0.1:1933/api/v1/content/read \
    -H "X-API-Key: $OV_API_KEY" --data-urlencode "uri=$CACHE_TEST_URI" \
    --data-urlencode 'raw=true' > /dev/null
done
curl -fsS -H "X-API-Key: $OV_API_KEY" http://127.0.0.1:1933/metrics \
  | grep '^openviking_ragfs_cache_requests_total'
```

非默认账户或用户需带上与文件写入相同的身份请求头。对比前后 `result="hit"` 的计数增量；启动成功或读取返回HTTP 200不等于缓存命中。若无命中，先检查缓存开关、文件大小和绕过规则，指标解释见[最佳实践](best_practices.md#看结果和缓存指标)。

可用 Provider：

| Provider | 适用场景 | 备注 |
|----------|----------|------|
| `redis` | 默认交付、普通网络环境 | 内置于RAGFS，支持standalone、Cluster和Sentinel |
| `dynamic` | YuanRong、Mooncake或闭源缓存系统 | 通过版本化C ABI从外部动态库加载 |

`MemoryMockProvider` 只用于单元测试和smoke test，不是生产配置项。

### Cache PathLock

将 `storage.agfs.pathlock.provider` 设为 `cache`，即可通过共享Redis
CacheRuntime协调多个OpenViking进程的路径锁。OpenViking会从顶层
`service_name` 生成PathLock Redis namespace。独立部署应使用不同
`service_name`。Cache PathLock只支持内置Redis Provider；分布式路径锁不会解除CachedFileSystem的单写者前提。

Redis HASH key按逻辑路径scope拆分：

```text
{service_name}:ov:pathlock:global:tokens
{service_name}:ov:pathlock:scope:_system:tokens
{service_name}:ov:pathlock:scope:account:{account}:tokens
```

`{service_name}` 是Redis Cluster hash tag，因此同一部署的PathLock key
仍位于同一slot。Tree冲突检查只扫描请求所属scope的HASH。`/` 和
`/local` 使用global HASH，但不会扫描account或 `_system` HASH。
跨scope batch会被拒绝。

不要混部仍使用旧单HASH key的版本和使用scope key的版本。先停止旧版本
写入，至少等待 `2 * lock_expire_secs` 让旧key过期，再启动新版本。

## 配置破坏性变更

旧缓存配置不再兼容，升级前需要完成迁移：

| 已删除配置 | 标准替代配置 |
|-----------|-------------|
| `storage.agfs.cache` | 顶层 `cache.provider` + `cache.params`，并设置 `storage.agfs.cachefs.backend="cache"` |
| `storage.agfs.queuefs.backend="redis"` 和 `queuefs.redis` | `storage.agfs.queuefs.backend="cache"`，并复用顶层 `cache` 配置 |
| Redis `mode="singleton"` | `mode="standalone"` |
| `tls_enabled=true` | endpoint使用 `rediss://` |
| `read_from_replica` | 已删除，所有读命令统一访问主节点 |

## DynamicProvider

OpenViking已内置DynamicProvider加载器和版本化C ABI。默认wheel不携带第三方SDK或Provider动态库；需要接入外部缓存系统时，独立部署Provider动态库并配置 `provider=dynamic`。

动态库必须导出以下版本化入口：

```text
openviking_cache_provider_v1
```

C 接口契约定义在 [`crates/ragfs/include/openviking_cache_provider_v1.h`](https://gitcode.com/boostkit/OpenViking/blob/0c7153840f625305486092a05d522b76a610bf23/crates/ragfs/include/openviking_cache_provider_v1.h)。Provider返回的数据必须使用Host allocator分配，遵守文档中的内存所有权和关闭语义，禁止异常穿过C ABI，并保证handle可以安全并发调用。

Provider发布物应注明ABI版本、目标OS/CPU、最低运行时版本、外部SDK版本、动态依赖和SHA256。依赖外部原生库时，由Provider发布方通过RPATH、`LD_LIBRARY_PATH` 或部署说明保证动态链接器能够找到依赖。

外部Provider可以独立升级，不需要重新构建默认OpenViking wheel；只有DynamicProvider ABI不兼容时，才需要同步升级OpenViking。

## 配置项

顶层 `service_name` 默认是 `"openviking-server"`，会为CacheFS、QueueFS cache backend、
Cache PathLock和cache-backed多写metadata提供Redis namespace。

顶层 `cache` 与 `storage` 并列：

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `provider` | str | 无 | Provider名称，支持 `redis` 和 `dynamic` |
| `params` | object | `{}` | Provider自有参数 |

`storage.agfs.cachefs` 支持以下业务配置：

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `backend` | str | `"local"` | `local` 沿用原逻辑；`cache` 启用CachedFileSystem |
| `max_file_size_bytes` | int | `1048576` | 允许进入缓存的最大完整文件大小 |
| `traversal_mode` | str | `"backend"` | `backend`：递归 API 使用后端原有遍历，适合作为基线；`cached_traversal`：在遍历中复用文件和目录缓存，适合符合单写者及失效前提的重复查询。查询结果未命中时仍可能复用缓存，实际收益需测量 |
| `bypass_prefixes` | list[str] | `[]` | 强制绕过缓存的路径前缀 |

`storage.agfs.pathlock` 控制PathLock存储：

| 参数 | 类型 | 默认值 | 说明 |
|------|------|--------|------|
| `provider` | str | `"filesystem"` | `filesystem`、`memory` 或 `cache` |
| `lock_expire_secs` | float | `30.0` | 锁stale超时；不得小于 `1.0` |

Redis 配置：

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `mode` | `"standalone"` | 可选 `standalone`（连接单机Redis）、`cluster`（连接Redis Cluster）、`sentinel`（经Sentinel发现主节点）；按实际拓扑选择，`endpoints` 分别填写对应节点地址，Sentinel还需 `master_name` |
| `master_name` | 无 | 仅 `mode="sentinel"` 时必填，填写Sentinel监控的主节点服务名 |
| `endpoints` | `["redis://127.0.0.1:6379"]` | Redis连接地址；`redis://` 使用明文传输，`rediss://` 使用TLS |
| `username` | `""` | Redis ACL用户名 |
| `password_env` | `""` | 存放Redis密码的环境变量名 |
| `pool_size` | `32` | 命令并发数 |
| `connect_timeout_ms` | `1000` | 连接超时 |
| `command_timeout_ms` | `20` | 命令超时 |
| `default_ttl_seconds` | `3600` | 默认TTL；`0` 表示不设置TTL |
| `tls_insecure_skip_verify` | `false` | 跳过 `rediss://` 证书校验，仅用于受控测试环境 |

所有Redis读命令均发送到主节点，避免QueueFS读取到延迟的队列状态。需要传输加密时使用Redis TLS，CacheRuntime不额外增加应用层数据加密格式。

DynamicProvider配置：

`cache.params.library` 由OpenViking用于加载动态库，其余字段由外部Provider定义并作为JSON传入 `create`。实际参数以Provider发布说明为准。

```json
{
  "cache": {
    "provider": "dynamic",
    "params": {
      "library": "/opt/openviking/providers/libopenviking_cache_provider.so",
      "endpoint": "127.0.0.1:31501",
      "request_timeout_ms": 5000
    }
  }
}
```

## 整体架构

RAGFS将Provider访问和各业务消费者分开：

- `CachedFileSystem`：实现文件系统语义，包括cache hit/miss、backend回源、回填、失效、generation校验和指标。
- `CacheRuntime`：向业务层提供统一基础操作，启动时绑定内置RedisProvider或外部DynamicProvider。
- `QueueFS` 和 `RedisPathLockProvider`：复用共享CacheRuntime存储队列和分布式锁。RedisPathLockProvider要求使用内置RedisProvider。

调用关系：

```text
OpenViking
  -> RAGFS / MountableFS
       |-> CachedFileSystem ------\
       |-> QueueFS cache backend --+-> shared CacheRuntime -> RedisProvider
       `-> RedisPathLockProvider --/                     `-> DynamicProvider
       `-> Backend FileSystem
```

CachedFileSystem和QueueFS可以使用RedisProvider或DynamicProvider。
RedisPathLockProvider依赖Redis Lua，因此只使用RedisProvider。文件系统语义
保留在CachedFileSystem；外部Provider只通过稳定C ABI提供key-value
基础操作。

## 缓存对象

RAGFS主要缓存三类对象。

### 文件缓存

文件key使用稳定命名空间和路径hash：

```text
<service_name>:ov:cache:v1:file:<hash(path)>
```

文件value是 `CacheEnvelope`，包含文件内容、对象类型、路径和generation快照。全量读取命中后，RAGFS会先校验envelope和generation，再返回内容。

默认策略会优先缓存 `.abstract.md` 和 `.overview.md` 这类摘要文件；超过 `max_file_size_bytes` 的文件不会进入缓存。非全量range read也会绕过缓存。

### 目录缓存

目录 key：

```text
<service_name>:ov:cache:v1:dir:<hash(path)>
```

目录缓存保存backend原始 `read_dir` entries，而不是权限过滤后的最终结果。权限、角色和agent context仍在OpenViking上层实时处理。

这样同一份目录缓存可以服务 `ls`、`tree`、`glob`、`grep` 的文件收集阶段，以及删除或移动前的路径收集。

### 子树Generation

子树generation key：

```text
<service_name>:ov:cache:v1:subtree:<hash(scope)>
```

`remove_all` 和目录 `rename` 可能让Provider中残留子孙key。RAGFS通过bump subtree generation，让旧envelope的generation快照失效，后续真实读取会回源并重建缓存。

## 一致性与失效

单写者场景下，RAGFS不需要分布式写锁。关键是按文件系统语义维护三类失效：

- 文件变更：删除或更新 `file_key(path)`，删除 `dir_key(parent)`。
- 目录变更：删除目录自身和父目录的 `dir_key`。
- 子树变更：对递归删除和目录rename bump `subtree` generation。

典型写入顺序：

```text
获取进程内操作锁
-> 执行backend变更
-> 更新或删除相关cache key
-> 必要时bump subtree generation
-> 返回结果
```

如果Provider失败，RAGFS会以backend为准，并让受影响路径进入短期bypass，避免继续读取可能陈旧的缓存。

## 请求合并

当多个请求同时读取同一个未缓存的小文件或目录时，`CachedFileSystem` 会用进程内inflight表合并请求：

```text
第一个miss请求成为leader，负责回源和回填。
后续相同key的请求成为follower，等待leader结果。
请求完成后删除inflight条目。
```

这只减少同一OpenViking进程内的重复backend访问，不改变Provider的一致性边界。

## 缓存策略

RAGFS 会自动绕过不适合缓存的路径：

- 锁文件：`.path.ovlock`、`*.lock`、`*.lck`
- 控制文件：`enqueue`、`dequeue`、`peek`、`ack`
- 瞬时状态：`heartbeat`、`lease`、`cursor`、`offset`、`pid`
- 用户通过 `bypass_prefixes` 指定的路径前缀

权限敏感目录建议加入 `bypass_prefixes`。如果目录原始entries本身就依赖调用者权限，不应缓存该目录。

## 故障与观测

缓存层不能影响文件系统正确性：

- `get` 失败：回源backend。
- `put` 失败：记录错误，路径进入bypass。
- `delete` 失败：记录错误，路径或scope进入bypass。
- Provider不可用：不返回旧缓存，以backend结果为准。

建议重点观察：

- cache hit / miss / bypass
- stale generation
- provider get / put / delete 延迟
- cache set / delete 失败
- inflight leader / follower / backend saved
- backend fallback 字节数

## 推荐使用顺序

1. 关闭缓存验证backend基线行为。
2. 用内置 `redis` 验证真实远程缓存收益。
3. 对高性能或闭源缓存系统使用独立发布的DynamicProvider `.so`。
4. 先缓存摘要文件和raw `read_dir`，再扩展到更多普通小文件。
5. 将锁、控制面和权限敏感路径加入 `bypass_prefixes`。

RAGFS缓存负责按文件系统语义失效，Provider负责决定缓存对象放在哪里。backend仍是事实来源，缓存命中必须先通过envelope和generation校验才会返回。

启用后，将重复读取和文件更新后的失效行为与基线比较。确认返回内容保持最新，再判断命中率提升是否带来收益。

## 修订记录

|文档版本| 发布日期   | 修改说明         |
|----------| ---------- | ---------------- |
|01| 2026-12-30 | 第一次正式发布。 |
