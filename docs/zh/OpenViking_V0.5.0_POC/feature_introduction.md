# 鲲鹏 950 记忆读写路径优化（POC）

本文说明 OpenViking 0.5.0 在鲲鹏 950（aarch64）上的记忆读写路径优化。代码见 [PR #31](https://gitcode.com/boostkit/OpenViking/pull/31)（补丁已包含 [PR #48](https://gitcode.com/boostkit/OpenViking/pull/48) 的读缓存失效修复），补丁位于 [patches/OpenViking\_V0.5.0\_POC/kunpeng950-memory-path-optimization.patch](../../../patches/OpenViking_V0.5.0_POC/kunpeng950-memory-path-optimization.patch)，同目录 `SHA256SUMS` 记录该补丁的 SHA-256，下载后可在该目录执行 `sha256sum -c SHA256SUMS` 校验，评测方法见[最佳实践](best_practices.md)。文中引用的 `benchmark-scripts/950/`、`benchmark-scripts/AMD/` 位于 [PR #32](https://gitcode.com/boostkit/OpenViking/pull/32)，该 PR 合入 `dev_v5.0_for_poc_261230` 后即在仓库根目录的 `benchmark-scripts/` 下；本 PR 只含文档与 patch。

## 1. 背景

记忆写入与检索是 Agent 会话里最频繁的两条链路。在 LoCoMo 评测中，每条消息触发一次提取提交，每道题触发一次检索和若干次正文读取，本地阶段的重复工作被放大到上千次：

- 每次 commit 都用同一组 memory schema 重新编译 Pydantic 模型与输出协议，与对话内容无关；
- 每次读文件前的权限判定都要查询一次账号级 ACL 开关（单次约 0.2\~0.3 ms），且要经过配置管理器的异步锁与调度；
- 同一个记忆文件在检索、组装、校验阶段被重复完整读取；
- 每次 `read_file` 先 `stat` 再 `read`，对已存在的文件多一次元数据探测；
- `/read` 对纯字符串结果仍走一遍 Pydantic 校验和二次序列化。

这些开销不改变数据语义，属于可以安全消除的重复工作，优化目标是压掉本地固定开销，不触碰召回、重排与模型调用参数。

## 2. 优化点总览

下表按收益/成本从高到低排列（P4→P3→P2→P0→P1），编号不代表执行顺序或优先级。

| 编号 | 优化点                    | 实现位置                                           | 做法                                     | 作用阶段 / 成本口径                       |
| -- | ---------------------- | ---------------------------------------------- | -------------------------------------- | --------------------------------- |
| P4 | 写入侧 prompt schema 模型缓存 | `session/memory/extract_loop.py`               | 按 schema 指纹等静态条件缓存模型类，进程内 LRU 8 组      | schema 阶段 5.7 ms/commit 中可复用的编译部分（节省量未单独拆分） |
| P3 | 账号 ACL 开关缓存            | `storage/viking_fs/_acl_cache.py`、`_access.py` | 缓存 `is_enabled(account)` 布尔，TTL 3 s    | 每次权限判定省 0.2\~0.3 ms               |
| P2 | 读内容缓存                  | `storage/viking_fs/_read_cache.py`、`_ops.py`   | 内存 LRU + 版本号失效 + TTL，key 按账号/用户/URI 隔离 | AGFS 正文读取 0.92 ms/题，重复读降为内存命中     |
| P0 | 读探测合并                  | `storage/viking_fs/_ops.py`                    | 先读、只在空内容时补 `stat`                      | 正常文件少一次 `stat`                    |
| P1 | `/read` 响应预编码          | `server/routers/content.py`                    | 纯字符串结果直接 `json.dumps`                  | 跳过响应模型校验与二次序列化                    |

全部优化由总开关控制：架构为 `aarch64`/`arm64` 且 `OPENVIKING_KUNPENG_OPT=1` 时生效。默认关闭，x86 上设置也不生效，升级本身不改变行为。

## 3. 各优化点说明

### 3.1 P4 写入：prompt schema 模型缓存

每次提取前会把 memory schema 编译成 Pydantic 模型、结构化 operations 模型和输出协议。这三者只与静态条件有关：

- memory schema 内容（`model_dump` 结果做 SHA-256，取前 16 位）
- 输出语言
- 输出格式（`extraction_output_format`）
- 全局 link 开关（`memory.link_enabled`）
- 只读 peer 范围（`peer_ids`）

优化按上述条件组成缓存键，命中后复用 `SchemaModelGenerator`、operations 模型与输出协议，命中后只读使用，`run()` 内不再修改其状态。schema 模板变化会改变指纹，缓存自动失效。

**开关设置**

```bash
export OPENVIKING_KUNPENG_OPT=1          # 总开关，必须
export OPENVIKING_PROMPT_SCHEMA_CACHE=0  # 需要关闭时设置；默认开启
```

**生效后表现**

- 首个 commit 正常编译并写入缓存，之后静态条件相同的 commit 直接复用模型类，`prompt_schema` 阶段不再重复构建；
- 缓存为进程内 LRU，最多 8 组，超出按最久未使用淘汰；
- schema 内容、输出语言、输出格式、link 开关、peer 范围任一变化都会生成新指纹并自动重建，不会读到旧模型；
- 命中后模型只读复用，提取结果、字段与输出格式不变；
- 指纹计算异常时打印 warning 并退回原生路径，不影响本次提取；
- 关闭后每个 commit 都重新编译，行为与 0.5.0 原生一致。

### 3.2 P3 鉴权：账号 ACL 开关缓存

只缓存一个字段：账号是否开启 ACL（`acl_manager.is_enabled(account_id)` 的布尔值），按账号分别缓存（每个账号一条），TTL 默认 3 秒。

这个字段不授予任何权限，只决定走哪条判定分支。命中缓存后，真正的可访问性判定（`_is_accessible` / `resolve_many`）仍逐 URI 执行，文件级 allow/deny 结论不进入缓存，不会出现「换用户复用上次允许结果」。

代价是 ACL 开关切换最多延迟一个 TTL 生效。

**开关设置**

```bash
export OPENVIKING_KUNPENG_OPT=1            # 总开关，必须
export OPENVIKING_ACL_ENABLED_CACHE=0      # 需要关闭时设置；默认开启
export OPENVIKING_ACL_ENABLED_CACHE_TTL=3  # TTL（秒），默认 3.0
```

**生效后表现**

- 每个账号首次 `is_enabled` 仍查询 ACL 管理器，之后 TTL 内的权限判定直接命中布尔值，省掉一次异步查询与配置锁；
- 只缓存「账号是否启用 ACL」这一位，文件级 allow/deny 仍逐 URI 判定，不会复用其他用户的结果；
- 控制台切换 ACL 开关后，本进程最多延迟一个 TTL（默认 3 秒）生效；
- `AclEnabledCache.stats()` 可查看 `enabled/entries/hits/misses/hit_rate/ttl_s`，用于确认是否命中；
- 关闭后每次判定都走原生 `is_enabled`。

### 3.3 P2 读：内容缓存

`read_file` 增加只读文本缓存，采用「内存 LRU + 版本号失效 + TTL 兜底」：

- key 为 `(account, user, uri)`，不跨用户命中；
- 鉴权在前：URI 解析与 `_ensure_access` 每次都执行，通过后才查缓存，命中时跳过路径映射和 AGFS 读盘；
- 写路径主动失效：写入、追加、删除、移动（含目录移动按前缀失效）都会让对应 URI 失效；失效通过版本号加 1 实现，缓存条目记录读取前版本，不一致即视为未命中；
- 竞态兜底：`读未命中 → 并发写 → 读线程回填旧内容` 时，回填条目携带旧版本号，后续读判为未命中；
- 容量与 TTL：默认 4096 条、单条不超过 256 KiB、TTL 600 秒，超长文件不缓存。

多 worker（`workers > 1`）时进程间没有失效通知，启动时自动关闭内容缓存（部署方显式设置时以其为准）；跨进程共享用上游 CacheFS。

**开关设置**

```bash
export OPENVIKING_KUNPENG_OPT=1               # 总开关，必须
export OPENVIKING_CONTENT_CACHE=0             # 需要关闭时设置；默认开启
export OPENVIKING_CONTENT_CACHE_TTL=600       # 可选，默认 600 秒
export OPENVIKING_CONTENT_CACHE_MAX_ENTRIES=4096              # 可选，默认 4096 条
export OPENVIKING_CONTENT_CACHE_MAX_ENTRY_BYTES=262144        # 可选，默认 256 KiB
```

**生效后表现**

- 同一 `(account, user, uri)` 第二次及以后的读取在内存命中，跳过路径映射与 AGFS 读盘；
- 写入、追加、删除、移动后对应 URI 版本号 +1，后续读取立即判为未命中并回源，不会返回旧内容；
- 超过 256 KiB 的文件不入缓存，仍走原路径；
- 单进程内 LRU 上限 4096 条，超限淘汰最久未使用条目；
- `workers > 1` 且未显式设置该变量时，启动日志会打印 `OpenViking content cache disabled: multi-worker mode ...` 并自动关闭；
- `ReadContentCache.stats()` 可查看 `hits/misses/hit_rate/entries/invalidations/ttl_s`，评测报告需注明是否命中缓存。

### 3.4 P0 读：探测合并

`read_file` 改为先读取、只在读到空内容时补一次 `stat`。AGFS 对不存在的文件返回空字节，因此空内容时用 `stat` 区分「空文件 / 目录 / 不存在」，正常文件少一次元数据探测。

目录读的错误契约保持不变：部分后端（如 LocalFS）读目录直接抛插件错误，优化路径先记录该错误，再用 `stat` 确认目标是目录，最终仍抛 `InvalidArgumentError`，`details` 为 `expected=file`、`actual=directory`，不会被吞掉或改写。

**开关设置**

```bash
export OPENVIKING_KUNPENG_OPT=1  # 唯一开关；P0 没有独立子开关
```

**生效后表现**

- 正常文件读取少一次 `stat`，返回内容与原生路径一致；
- 读到空内容时补一次 `stat`，仍能区分「空文件 / 目录 / 不存在」；
- 目录读取仍按原契约抛 `InvalidArgumentError`（`expected=file`、`actual=directory`）；
- 关闭总开关后，每次 `read_file` 恢复为「先 `stat` 再读」。

### 3.5 P1 服务端：`/read` 响应预编码

`/read` 返回纯字符串时直接构造 `Response(status="ok", result=...)` 并 `json.dumps` 输出，跳过框架的响应模型校验与二次序列化；其他类型仍走原生 `Response` 路径。快路径仍通过 `Response` 模型构造 payload，`error` / `telemetry` / `profile` 字段与原生路径一致。

**开关设置**

```bash
export OPENVIKING_KUNPENG_OPT=1     # 总开关，必须
export OPENVIKING_READ_FAST_JSON=0  # 需要关闭时设置；默认开启
```

**生效后表现**

- `/read` 返回纯字符串时直接输出预编码 JSON，响应字段 `status` / `result` / `error` / `telemetry` / `profile` 与原生路径一致；
- 非字符串结果（结构化 payload）仍走原生 `Response` 路径；
- 客户端感知不到差异，仅省掉一次 Pydantic 校验与二次序列化；
- 关闭后全部请求走原生路径。

## 4. 配置项

| 环境变量                                       | 默认       | 说明                                                          |
| ------------------------------------------ | -------- | ----------------------------------------------------------- |
| `OPENVIKING_KUNPENG_OPT`                   | 关闭       | 总开关；仅 aarch64 且显式设为 1 时生效                                   |
| `OPENVIKING_PROMPT_SCHEMA_CACHE`           | 开启       | P4 schema 模型缓存；`=0` 关闭                                      |
| `OPENVIKING_ACL_ENABLED_CACHE`             | 开启       | P3 ACL 开关缓存；`=0` 关闭                                         |
| `OPENVIKING_ACL_ENABLED_CACHE_TTL`         | `3.0`    | ACL 开关缓存 TTL（秒）                                             |
| `OPENVIKING_CONTENT_CACHE`                 | 开启       | P2 内容缓存；`=0` 关闭；多 worker 自动关闭                               |
| `OPENVIKING_CONTENT_CACHE_TTL`             | `600`    | 内容缓存 TTL（秒）                                                 |
| `OPENVIKING_CONTENT_CACHE_MAX_ENTRIES`     | `4096`   | 内容缓存最大条目数                                                   |
| `OPENVIKING_CONTENT_CACHE_MAX_ENTRY_BYTES` | `262144` | 单条缓存最大字节数（256 KiB）                                          |
| `OPENVIKING_READ_FAST_JSON`                | 开启       | P1 预编码；`=0` 关闭                                              |
| `workers > 1`（多 worker）                    | —        | 内容缓存自动关闭，避免进程间读到旧内容；显式设置 `OPENVIKING_CONTENT_CACHE` 时以显式值为准 |

表中除总开关外的各项只在 `OPENVIKING_KUNPENG_OPT=1` 且运行在 aarch64 时生效，只设置子开关不会产生效果。

开关类变量（`OPENVIKING_PROMPT_SCHEMA_CACHE`、`OPENVIKING_ACL_ENABLED_CACHE`、`OPENVIKING_CONTENT_CACHE`、`OPENVIKING_READ_FAST_JSON`）在每次调用时读取；TTL 与容量类变量（`*_TTL`、`*_MAX_*`）在模块导入时读取。实际部署通过环境变量注入，修改任何一项都应重启服务。逐个关闭的具体位置与操作步骤见 [4.1](#41-优化项开关方式)。

多 worker 需要跨进程共享缓存时，改用上游 CacheFS（0.5.0 源码已包含 PR volcengine/OpenViking#2520 引入的 CacheProvider 架构）：配置 `storage.agfs.cachefs.backend=cache` 与共享的 `cache.provider`（如 `redis`）。

### 4.1 优化项开关方式

五个优化点对应的关闭开关与关闭后的行为：

| 优化点 | 关闭开关                    | 关闭后行为                        |
| --- | ----------------------- | ---------------------------- |
| P4  | `OPENVIKING_PROMPT_SCHEMA_CACHE=0` | 每个 commit 重新编译 schema 模型，回到原生开销 |
| P3  | `OPENVIKING_ACL_ENABLED_CACHE=0`   | 每次权限判定都查询一次 ACL 管理器          |
| P2  | `OPENVIKING_CONTENT_CACHE=0`       | 每次 `read_file` 都走 AGFS 读盘     |
| P0  | 无独立开关，只能设 `OPENVIKING_KUNPENG_OPT=0` | `read_file` 恢复「先 `stat` 再读」 |
| P1  | `OPENVIKING_READ_FAST_JSON=0`      | `/read` 全部走原生 `Response` 路径   |

**方式一：鲲鹏 950 评测套件**

1. 打开 `benchmark-scripts/950/run_all_opt4.sh`，找到容器启动段的 `docker run`（以 `-e OPENVIKING_KUNPENG_OPT=1` 那段为锚点），其中注入的是：

   ```bash
   -e OPENVIKING_KUNPENG_OPT=1 \
   -e OPENVIKING_PROMPT_SCHEMA_CACHE=1 \
   -e OPENVIKING_READ_FAST_JSON=1 \
   -e OPENVIKING_CONTENT_CACHE_TTL=600 \
   -e OPENVIKING_ACL_ENABLED_CACHE=1 \
   -e OPENVIKING_ACL_ENABLED_CACHE_TTL=3 \
   ```

2. 把要关闭的那一项从 `1` 改成 `0`。例如只关 P2 读内容缓存（该项默认开启；镜像 `ENV` 只提供默认值，`docker run -e` 直接覆盖，追加一行即可）：

   ```bash
   -e OPENVIKING_CONTENT_CACHE=0 \
   ```

3. 重新执行 `bash run_all_opt4.sh`。脚本会先 `docker rm -f` 旧容器再启动新容器，**不需要重建镜像**；`Dockerfile.opt4` 里的 `ENV` 只是镜像默认值，`docker run -e` 的优先级更高。

**方式二：AMD 对照套件**

AMD 套件的变量写在 `benchmark-scripts/AMD/build_context/Dockerfile.opt4` 顶部的 `ENV`，容器由 `scripts/ov_spec_compare.py` 启动且不转发这些变量。修改该文件的 `ENV` 为 `0` 后执行 `REBUILD=1 bash run_all_opt4.sh` 重建镜像。注意 x86\_64 上总开关本身就不生效，这一步只用于验证「优化点仅在 ARM 生效」。

**验证是否已关闭**

```bash
# 总开关：需 aarch64 且显式开启才为 True
docker exec <容器> python3 -c \
  "from openviking import _kunpeng_opt as k; print('arm', k.is_kunpeng(), 'enabled', k.enabled())"
# P2 内容缓存
docker exec <容器> python3 -c \
  "from openviking.storage.viking_fs._read_cache import cache_enabled; print('cache', cache_enabled())"
```

关闭后对应输出应为 `False`。

**完全回滚**

设置 `OPENVIKING_KUNPENG_OPT=0`（或直接删除该变量，默认即关闭），五个优化点会一起回到 0.5.0 原生路径，适用于排障和基线对照。

## 5. 写入检索口径与准确率

> **数据说明**：本章所有数值均来自本地自验证，为本地自验证的示例数据，仅用于说明统计口径与量级。

数据口径：48T96G 绑核（node7，CPU 336-383），优化版入口 `bash run_all_opt4.sh`，LoCoMo sample0（19 个会话 / 61 次 commit / 152 道题）。写入按 commit 平均（ms/commit），检索按题平均（ms/题），两者基数不同，不可相加；数据分别取自 `metrics/import_success.csv` 与 `metrics/search_telemetry_raw.jsonl`。

### 5.1 写入口径（7 组，ms/commit，本地自验证示例）

| 写入分组        | 组成                                                                                                             |    avg |    p50 |    p95 |
| ----------- | -------------------------------------------------------------------------------------------------------------- | -----: | -----: | -----: |
| 提交准备        | `context_prepare`                                                                                              |  0.779 |  0.772 |  0.935 |
| 归档摘要(本地)    | `archive_summary.input_prepare` + `archive_summary.persist`                                                    |  0.000 |  0.000 |  0.000 |
| 长期记忆准备      | `long_term.default_files` + `long_term.context_prepare`                                                        |  3.387 |  3.296 |  3.822 |
| 记忆抽取(本地)    | `extract.long_term` 的 `prompt_schema` / `json_parse` / `resolve_operations` / `existing_check` / `patch_validate` / `finalize` | 14.326 | 13.183 | 23.297 |
| 流式合并(本地)    | `long_term.streaming.route` + `long_term.streaming.patch_merge`                                                 |  0.271 |  0.107 |  1.027 |
| 长期记忆收尾      | `long_term.memory_diff` + `long_term.memory_diff_build`                                                         |  1.028 |  0.951 |  1.435 |
| 关系与提交       | `active_count_update` + 提交总耗时扣除 `context_prepare`、`parallel_extraction`、`queue_drain` 后的残差                         |  0.694 |  0.624 |  0.791 |
| **7 组合计**   | 上述 7 组之和                                                                                                       | **20.484** |      — |      — |

表中为本地自验证的示例数据（61 commit）。归档摘要分支在本轮样本中未触发，故该行 avg/p50/p95 均为 0。

口径说明：

- 阶段值取遥测 `stages[key].duration_ms`，缺省记 0；`avg = fmean`，p50 / p95 为线性插值分位，聚合基数为 commit 数；
- 模型调用（`.llm_call`、embedding）不计入 7 组，分组名中的「(本地)」即排除模型耗时后的本地阶段；
- 7 组合计为逐 commit 的 7 组之和再取平均，不含模型调用与并发等待，因此小于提交总耗时；
- 「关系与提交」= `active_count_update` + `max(提交总耗时 − context_prepare − parallel_extraction − queue_drain, 0)`。残差只扣除这三个 key，模型调用与并发等待都包含在被扣除的 `parallel_extraction` 内，因此不与「不含模型调用与并发等待」的口径冲突，残差主要是 `relation_update` 与未打点的收尾/调度。

参考行（用于核对总耗时与本地占比，不属于 7 组）：

| 参考项                    |         avg |         p50 |         p95 |
| ---------------------- | ----------: | ----------: | ----------: |
| 总耗时                    | 108,722.492 | 113,196.481 | 177,299.242 |
| local 残差               |   1,399.665 |     737.810 |   5,066.679 |
| 上下文预取（prefetch）        |   1,201.153 |     675.897 |   5,006.244 |
| 本地净值 = local − prefetch |     198.511 |      50.172 |     792.367 |

其中 `local = 总耗时 − max(归档分支模型耗时, 长期分支模型耗时 + window_wait)`，所有残差取 `max(·, 0)`。本地净值还包含 7 组之外的未细分残差（调度、队列、未打点开销），与 7 组合计不是同一口径，不能互相替代。

7 组合计 20.484 ms 只覆盖已打点的本地阶段：相对 local 残差 1,399.665 ms 约占 1.5%，其中 1,201.153 ms 是已单列的上下文预取；扣除预取后的本地净值 198.511 ms 中，7 组约占 10%，其余为调度、队列等待与未打点残差。

### 5.2 检索口径（服务端 5 项，ms/题，本地自验证示例）

| 检索阶段            | 组成                                     |  本版本 |
| --------------- | -------------------------------------- | ---: |
| 查询准备            | `request_prepare` + `collection_check` | 0.234 |
| 向量召回            | `vector_retrieval`                     | 1.496 |
| 结果处理            | `result_processing`                    | 0.013 |
| 正文读取（AGFS）     | 每个请求的 AGFS 跨度区间并集之和              | 0.917 |
| 正文读取（服务处理）   | 每个请求的服务端墙钟 − 对应 AGFS 区间并集        | 34.266 |
| **5 项合计**       | 上述 5 项之和                            | **36.926** |

表中为本地自验证的示例数据（152 题）。

口径说明：

- 查询准备、向量召回、结果处理取自同批问题的独立 `find` 回放，按 HTTP 段 `http_wall_ms` 统计（缺失时回退 `summary.duration_ms`）；
- 正文读取两项取自服务端 AGFS spans：AGFS 按区间并集计算，避免重叠区间重复计时；服务处理 = 墙钟 − AGFS 并集，含解压、拼接与序列化；
- 「正文读取（服务处理）」34.266 ms 占 5 项合计 36.926 ms 的 93%，主要来自解压、拼接与序列化；P0/P2 只作用于 AGFS 读取（0.917 ms），不要用 34.266 ms 判断 P0/P2 的收益空间；
- 聚合基数为题数（152 题），合计为逐题合计的平均；
- 该口径只覆盖服务端检索，不含客户端网络耗时。

### 5.3 准确率（本地自验证示例）

本地自验证的 152 题全量问答后，用 `benchmark/locomo/openviking/judge.py`（LoCoMo lenient 口径）判分，结果如下：

| 类别               |              结果 |
| ---------------- | --------------: |
| cat1 multi-hop   |   30/32 = 93.8% |
| cat2 temporal    |   34/37 = 91.9% |
| cat3 open-domain | 13/13 = 100.0% |
| cat4 single-hop  |   60/70 = 85.7% |
| 总体               | 137/152 = 90.1% |

判分为 LLM 判分，单题级别的差异属于正常波动；优化只消除本地重复开销，不改变召回内容与答案口径。

## 6. 代码与用例

| 路径                                                        | 作用                    |
| --------------------------------------------------------- | --------------------- |
| `openviking/_kunpeng_opt.py`                              | 总开关（架构 + 环境变量）        |
| `openviking/session/memory/extract_loop.py`               | P4 prompt schema 模型缓存 |
| `openviking/storage/viking_fs/_acl_cache.py`、`_access.py` | P3 ACL 开关缓存与接入        |
| `openviking/storage/viking_fs/_read_cache.py`             | P2 读内容缓存              |
| `openviking/storage/viking_fs/_ops.py`                    | P0 探测合并、写路径失效、目录读错误契约 |
| `openviking/server/routers/content.py`                    | P1 `/read` 预编码        |
| `openviking/server/bootstrap.py`                          | 多 worker 自动关闭内容缓存     |

回归用例：

- `tests/session/test_extract_prompt_schema_cache.py`
- `tests/storage/test_acl_enabled_cache.py`
- `tests/storage/test_viking_fs_read_cache.py`
