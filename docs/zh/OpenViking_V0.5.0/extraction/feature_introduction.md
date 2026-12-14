# 确定性记忆抽取与证据融合检索

本特性提供可配置的确定性记忆抽取、原文证据融合及来源生命周期管理。纯文本候选生成由规则和NLP完成，减少该阶段的LLM调用；记忆写入仍复用共享更新器、既有模板和账户隔离。

本文适用于官方 `v0.5.0` 基线加本交付仓库的[记忆抽取补丁](../../../../patches/OpenViking_V0.5.0/deterministic-memory-extraction.patch)，以补丁提供的能力为准；不能仅凭版本号判断新增接口是否可用。

确定性抽取适用于规则和NLP能够识别的纯文本事实、数量及明确事件，并保留原文来源；需要LLM处理复杂表达时可显式切回ReAct，按业务数据验证质量。只需基础原文检索时使用 `legacy`；需要规则补查询以及记忆、事件、图或时间辅助证据时使用 `coverage`。不适用条件见[使用边界](#使用边界)。

## 快速开始

按[最佳实践](best_practices.md#安装依赖和-nlp-模型)在 Python 3.11 独立环境中安装依赖。中文大、小模型均需安装与 NumPy 兼容的 `spacy-pkuseg`。以下示例使用大模型：

```bash
python -m pip install '.[deterministic]' 'spacy==3.8.18' 'spacy-pkuseg==1.0.2' 'numpy==1.26.4'
python -m spacy download en_core_web_lg
python -m spacy download zh_core_web_lg
python -c 'import spacy; spacy.load("en_core_web_lg"); spacy.load("zh_core_web_lg")'
```

**已有配置请跳过 `openviking-server init`**，该命令可能重写 `ov.conf`，覆盖自定义 embedding 地址和请求参数。仅在首次部署且无配置时运行该命令，默认生成 `~/.openviking/ov.conf`。

先备份配置，再在实际启动服务使用的 `ov.conf` 的 `memory` 中合并以下设置，保留已有存储、模型和鉴权配置。若使用自定义位置，修改并通过 `--config` 指定同一文件：

```json
{
  "memory": {
    "extraction_enabled": true,
    "deterministic_extract_enabled": true,
    "spacy_model_en": "en_core_web_lg",
    "spacy_model_zh": "zh_core_web_lg",
    "evidence_graph_write_enabled": true
  }
}
```

```bash
openviking-server doctor
openviking-server --config ~/.openviking/ov.conf
```

正常添加消息并提交会话即可触发归档和后台抽取，无需新的抽取接口。提交返回 `task_id` 后，用相同的写入身份查询任务；以下示例需要 `curl` 和 `jq`：

```bash
export OV_API_KEY='<当前用户的服务凭据>'
export TEST_USER='<写入时的用户ID>'
export TASK_ID='<提交返回的task_id>'
curl -fsS "http://127.0.0.1:1933/api/v1/tasks/$TASK_ID" \
  -H "X-API-Key: $OV_API_KEY" -H "X-OpenViking-User: $TEST_USER" \
  > task.json
jq '.result | {status, result}' task.json
```

非默认账户还需带上与写入相同的 `X-OpenViking-Account` 请求头。`pending`、`running` 或 `cancelling` 不是成功终态；继续查询，直到 `completed`，遇到 `failed`、`cancelled` 或超时则先处理失败。可直接使用[最佳实践的有界轮询示例](best_practices.md#写入和提交示例)。

任务完成后，将下文查询中的 `query` 换成刚提交的内容或相关问题：核对 `evidence` 中的原文和来源，在启用 `use_memories` 后检查预期事实及其来源，并查看 `diagnostics.embeddings` 的向量覆盖率和pending/failed数。若需语义检索，应先确认所需向量就绪；任务完成或HTTP 200均不能单独证明所有向量已生成。

## 抽取对象

| 类型 | 内容 |
| --- | --- |
| facts | 个人陈述、数量变化与精选助手建议；保留总量/增量/观测类型、范围及原始时间表达 |
| entities | 已确认实体、相关事实及有方向的关系；并发合并保留其他来源记录 |
| events | 有明确主体且已发生的事件、来源范围和事件时间；计划不直接视为完成事件 |

记忆保留 `fact_records`、`source_turn_ids` 和 `source_quotes`，可以回到原始消息核验。具名人物用于确认陈述主体，通信角色 `user` / `assistant` 不代替人物身份。会话的 `memory_policy`、允许类型以及self/peer隔离继续生效。

## 证据融合检索

OpenClaw 插件在服务端启用确定性抽取时可使用 `ov_find_evidence`。工具接受 `query` 或 `question`，同时提供时优先使用 `query`。`limit` 默认为 50，范围为 1–50。成功时从 `content` 读取原文和事实，调用方无需再读取 `details`。

新接口 `POST /api/v1/search/find_evidence` 返回已归档原文及来源核验后的事实。下例使用 coverage，并开启所有辅助通道；认证信息和用户需与写入时一致。

```bash
export OV_API_KEY='<当前用户的服务凭据>'
export TEST_USER='<写入时的用户ID>'
curl -fsS -X POST http://127.0.0.1:1933/api/v1/search/find_evidence \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $OV_API_KEY" -H "X-OpenViking-User: $TEST_USER" \
  -d '{
    "query": "我之前完成了多少篇文章？",
    "strategy": "coverage",
    "top_k": 15,
    "candidate_limit": 50,
    "max_supplementary_queries": 2,
    "use_semantic": true,
    "use_memories": true,
    "use_events": true,
    "use_graph": true,
    "use_time": true
  }'
```

`target_uri` 默认为当前用户根目录；显式设置时也必须为有权限的 `viking://user/{user_id}` 根 URI。调用方使用 `evidence` 和 `facts` 构建回答提示，接口本身不生成答案。开关开启不代表所有问题都会命中对应通道，实际贡献、截断和降级情况见 `diagnostics`。

## 配置项

| 参数 | 设置位置 | 默认值 | 说明 |
| --- | --- | --- | --- |
| `memory.extraction_enabled` | `ov.conf` | `true` | 长期记忆抽取总开关；关闭时仍可归档会话，但不执行记忆抽取；设为 `true` 后再由下一项选择确定性抽取或ReAct |
| `memory.deterministic_extract_enabled` | `ov.conf` | 未设置 | 显式 `true` 启用，`false` 切回ReAct；未设置时读取 `OV_DETERMINISTIC_EXTRACT`，仅 `0` 关闭，默认开启 |
| `memory.spacy_model_en` / `spacy_model_zh` | `ov.conf` | `en_core_web_sm` / `zh_core_web_sm` | 可改用示例中的lg模型；模型缺失时告警并规则降级 |
| `memory.evidence_graph_write_enabled` | `ov.conf` | `false` | 在后续归档时建立实体和时间窗口图 |
| `strategy` | `find_evidence` 请求体 | `legacy` | 可选 `legacy`（基础原文检索，可选语义检索）或 `coverage`（增加有界补查询、来源核验及融合证据选择；需要辅助通道时选择此项） |
| `top_k` / `candidate_limit` | `find_evidence` 请求体 | 15 / 50 | 最终原文预算 / 候选上限，取值均为1–50 |
| `max_supplementary_queries` | `find_evidence` 请求体 | 2 | 规则补查询次数，取值0–3，不调用LLM |
| `use_semantic` | `find_evidence` 请求体 | `false` | 使用当前账户的embedding检索原文 |
| `use_memories` / `use_events` / `use_graph` / `use_time` | `find_evidence` 请求体 | 均为 `false` | 辅助通道，要求 `strategy=coverage` |
| `event_top_k` | `find_evidence` 请求体 | 2 | 事件候选数，取值1–20 |

## 整体架构

```text
会话归档 -> 用户原文索引（含来源、向量和可选图）
        \-> 确定性抽取 / ReAct -> 共享更新器 -> 记忆及向量索引

find_evidence coverage
  -> 词法、语义和规则补查询
  -> 记忆、事件、图及时间信号
  -> 授权原文核验、去重、相邻问答组选择
  -> evidence / facts / diagnostics -> 应用侧回答模型
```

原文索引保存在当前账户的 `viking://user/{user_id}/.index/evidence.json`，经VikingFS按请求身份读写。词法与语义在候选层融合，重复来源不会因多次命中而重复加票；有界的相邻问答组保留同话题上下文，不通过时间接近拼接不同会话。

## 来源生命周期与可靠性

- **删除会话**：沿用 `DELETE /api/v1/sessions/{session_id}`，撤销原文索引、图成员及受影响记忆支持，保留共享卡片的其他来源；清理失败可重试。
- **修正消息**：使用 `PUT /api/v1/sessions/{session_id}/messages/{message_id}`，请求体为 `{"content":"修正后的内容"}`。已归档消息更新原文并重新抽取；未归档消息在后续提交时抽取。仅支持单个文本 part，任务运行中可能冲突。
- **向量补偿**：原文向量暂时失败时持久化 pending 状态，后台退避补偿，包括首次调用最多 6 次。达到上限或遇到永久错误后标记为 `failed`，不再自动补偿。写回前复核来源，避免覆盖已删除或修正的数据。
- **诊断**：`diagnostics.embeddings` 显示向量覆盖率及缺失、pending、failed 数；权限、存储和解析错误不会伪装为“未命中”。

## 使用边界

纯文本候选阶段零LLM不代表会话全流程零模型调用。摘要、多模态处理、部分合并、embedding和回答仍使用现有模型链路；确定性抽取失败不会自动回退到ReAct。

原文索引使用用户级JSON快照，尚未改为面向超大历史的增量数据库。历史会话索引和图不会自动补建，没有补偿状态的历史缺失向量不自动回填。规则和NLP仍可能误判，例如把歌曲名Yesterday识别为时间，需按实际业务验证质量。

本特性不依赖CacheFS，也不修改QueueFS或PathLock实现。质量和Token收益按[最佳实践的 LoCoMo 对照流程](best_practices.md#如何做性能测试)验证；现有 `run_eval.py` 使用 `find`，没有coverage开关，整体检索融合评测需由外置runner接入新接口。

## 修订记录

|文档版本| 发布日期   | 修改说明         |
|----------| ---------- | ---------------- |
|01| 2026-12-30 | 第一次正式发布。 |
