# OV Middleware 测试指南

部署环境按 [DEPLOYMENT.md](DEPLOYMENT.md) 准备。单元测试与隔离集成测试使用确定性替身；真实服务和业务验收使用实际 OV、模型与工具，分别记录结果。

正式验证依次执行部署指南中的镜像准备、配置、服务启动与数据集初始化，再执行本文的 UT、ST 和业务案例。部署完成后保存宿主机 IP、源码版本、镜像 ID、有效配置和数据集版本。仅进行部署验收时，以 `container.sh check` 收口；正式测试使用固化的代码、配置和数据集，另行保存测试结果。

## 1. 单元与隔离集成测试

从仓库根目录执行：

```bash
LITELLM_LOCAL_MODEL_COST_MAP=true python -m pytest -o addopts='' -q \
  tests/unit/ov_context \
  tests/integration/ov_context \
  tests/client/test_http_request_identity.py
```

容器中使用镜像内的 Python 与依赖：

```bash
bash examples/deepagents_ov_context/scripts/container.sh run \
  python -m pytest -o addopts='' -q \
  tests/unit/ov_context tests/integration/ov_context \
  tests/client/test_http_request_identity.py
```

| 目录 | 覆盖范围 |
|---|---|
| `tests/unit/ov_context/` | Reader 排序与预算、消息格式、组装、工具回读、配置、页面及验收脚本的负向控制 |
| `tests/integration/ov_context/` | 真实 LangChain／DeepAgents 图、Hook 组合、Writer／Reader 契约、状态恢复、Chat HTTP/SSE 与 SQLite |
| `tests/client/test_http_request_identity.py` | SDK 请求级身份、认证模式及共享默认请求头 |
| `tests/ov_context_support/` | 上述测试共用的配置、消息、SDK 和服务替身 |

`test_chat_context_policy.py` 验证 Chat 的预算职责：OV 组使用 Middleware 计数器与配置；无 OV 组使用 DeepAgents 原生摘要的默认计数及压缩。`test_chat_model_profile.py` 验证会话窗口配置与共享模型隔离。

这些测试可控制失败、超时和并发时机；通过结果用于验证代码契约和异常处理。

## 2. ST 系统测试

入口为 [真实服务验收入口](../../../tests/st/ov_context/run.py)，连接独立验证部署：

```bash
bash examples/deepagents_ov_context/scripts/container.sh run python -m \
  tests.st.ov_context.run \
  --ov-url http://127.0.0.1:1933 \
  --api-key-file /config/ov/service.key \
  --model-config /config/models.local.json \
  --output-dir /opt/openviking/result/st/ov_context
```

覆盖 I01–I09：多轮会话、真实进程重启、提交进度恢复、长工具压缩与回读、多身份并发、归档后刷新、跨会话记忆召回、OV 网络故障与取消恢复。

专用容器的 SIGKILL、连续三次容量压缩及持续压力通过 `--extended` 显式启用。测试控制器会校验专用容器标签与端口。

ST 同时覆盖 I01–I09 与 Writer、上下文和多租户检查。组件用例使用已知答案的合成订单与审计日志，连接真实 Middleware、SDK、模型和工具，与其他 ST 统一执行并生成 JUnit、pytest 日志及逐项证据。

| 检查项 | 主要断言 |
|---|---|
| `writer` | 长工具短视图及原文、超过 100 条分批、游标、并行工具关联与原对象保留 |
| `matrix` | 实际模型输入的系统／身份前缀、跨会话隔离、串行／并发耗时与 usage 归属 |
| `compression` | 真实归档、关键信息保留、正文缩减率与完整输入预算 |
| `restart` | SQLite 跨进程恢复、消息及工具关联、已完成工具执行次数 |
| `collision` | 应用拒绝跨 peer 复用 Session，拒绝发生在新增 OV 请求前 |
| `logs` | commit、召回、压缩与异常事件可关联到对应会话 |
| `index` | 记忆正文与可检索候选的一致性 |

压缩与索引一致性在同一用例中先后检查，共用该次归档产生的记忆。跨进程恢复使用内部 worker，共用 ST 指定的 OV 地址、凭据文件和模型配置。

按检查项筛选时使用同一入口的 `--select`，例如 `--select 'component_acceptance and (writer or compression)'`。并发会话数通过 `--parallelism` 配置，组件每阶段超时通过 `--case-timeout` 配置，默认分别为 4 和 300 秒。所有结果保存在本次 ST 输出目录。

## 3. Chat 接口验收

以下脚本通过实际 Chat HTTP/SSE 发起任务，与页面共用执行链路。

**冒烟验收：**

```bash
bash examples/deepagents_ov_context/scripts/container.sh smoke
```

检查 SSE、工具消息、同会话 checkpoint 复用、从 OV 恢复和工具配对。

**多用户与多 Agent：**

```bash
bash examples/deepagents_ov_context/scripts/container.sh run python -m \
  tests.st.ov_context.validate_multi_session \
  --url http://127.0.0.1:1934 --parallelism 2 \
  --output /opt/openviking/result/office/multi-session/results.json
```

新建 5 个会话并执行工具、checkpoint 续聊和 OV 恢复三个阶段。每次检查实际模型输入、消息 ID、工具调用与结果配对及随机会话标记；续聊问题省略旧标记，以验证历史延续。多 account 的隔离由第 2 节真实服务集成测试覆盖。

**跨会话记忆：**

```bash
bash examples/deepagents_ov_context/scripts/container.sh run python -m \
  tests.st.ov_context.validate_memory \
  --chat-url http://127.0.0.1:1934 --ov-url http://127.0.0.1:1933 \
  --api-key-file /config/ov/service.key --timeout 300 \
  --output /opt/openviking/result/office/memory/results.json
```

通过 Chat 写入偏好、提交提取，等待真实记忆可检索，再验证原会话、新会话、同 user 的另一 Agent 和另一 user。通过条件包含实际召回注入、回答使用偏好、归档边界及身份隔离。

## 4. 业务案例与记忆对比

[办公案例性能测试总览](../../../benchmark/office/README.md)介绍五个案例的任务和评价指标。按[部署指南第 7 章](DEPLOYMENT.md#7-办公案例数据集部署)准备数据、账号和独立工作区。正式对照使用本章的统一入口，部署指南中的单轮命令可用于调试。

H 是记忆准备轮，提示词包含执行方法指导。Q 是性能测试轮，原生组和普通记忆组使用相同的任务提示、初始数据、模型和评分规则。手工执行与脚本执行共用下列模板。

| 案例 | H | Q |
|---|---|---|
| 邮件正文导出 | [H.md](../../../benchmark/office/tasks/mail/H.md) | [Q.md](../../../benchmark/office/tasks/mail/Q.md) |
| 六项报工 | [H.md](../../../benchmark/office/tasks/timesheet/H.md) | [Q.md](../../../benchmark/office/tasks/timesheet/Q.md) |
| 六场会议 | [H.md](../../../benchmark/office/tasks/schedule/H.md) | [Q.md](../../../benchmark/office/tasks/schedule/Q.md) |
| PPT 更新 | [H.md](../../../benchmark/office/tasks/ppt_update/H.md) | [Q.md](../../../benchmark/office/tasks/ppt_update/Q.md) |
| 资料生成文档 | [H.md](../../../benchmark/office/tasks/reqdoc_generation/H.md) | [Q.md](../../../benchmark/office/tasks/reqdoc_generation/Q.md) |

日程、报工和邮件可在仓库根目录渲染任务。以邮件 H 为例，工作区名称和页面地址须与部署环境一致。

```bash
python -m benchmark.office.tasks --case mail --phase H --workspace mail-h --page-url http://127.0.0.1:19482
```

邮件使用 `office-mail-h3-q6-v2` 数据集。H 有三个准备目标，Q 有六个验收目标，两阶段使用独立的主题、日期、正文和标识。旧单项工作区需换用新的命名空间重新准备。

### 4.1 配置与验收预算

从同一提交部署 Chat、OV、办公页面、执行脚本和评分服务。以下命令均从仓库根目录执行。

#### 生成 Chat 环境配置

在部署机上查看普通记忆组的执行参数，并生成 Chat 环境文件。

```bash
python -m benchmark.office.suites.benchmark show
python -m benchmark.office.suites.benchmark chat-env > office-benchmark.env
```

将 `office-benchmark.env` 加载到 Chat 服务。服务地址、账号、密钥和代理由部署系统提供。生成开启 Thinking，记忆提取关闭 Thinking。五案均启用 `pptx`、`office-documents`、`data-analysis` 和 `agent-browser`。

- [公共配置](../../../benchmark/office/benchmark.json)指定生成、提取和评分模型、向量模型、工具版本、召回策略及分案例参数。
- [各案例目录](../../../benchmark/office/cases/)下的 `execution.json` 指定召回详情、Token 与字符上限和运行超时。两处共有字段必须一致。以 `show` 输出核对合并后的参数，配置变更后创建新会话。
- [评分策略](../../../benchmark/office/evaluation/policy.json)定义业务时间预算和重复次数。邮件的目标数和预算取自[邮件验收配置](../../../benchmark/office/cases/mail/spec.json)。业务预算用于评分，超出预算仍需统计到运行结束。

| 案例 | Q轮预算／秒 | 质量统计 |
|---|---:|---|
| 日程会议 | 450 | 六项业务子任务通过率 |
| 报工登记 | 300 | 六项业务子任务通过率 |
| 邮件整理 | 550 | 六项业务子任务通过率，允许附带对应准确主题 |
| PPT更新 | 120 | 六项修改及完整回读的预算内通过率 |
| 资料生成文档 | 550 | 六章等权、27个检查点的综合得分 |

#### 切换模型

在 `benchmark/office/benchmark.json` 中设置 `model`（请求使用的模型 ID）和 `response_model`（服务实际返回的模型名）。同步更新 Chat、OV 提取和评分服务的部署配置。`chat-env` 只生成运行参数，不修改服务的模型 ID。更换模型后重新生成预检回执，使用新的运行目录。单轮目录中的 `validation-config.json` 是校验记录，不作为配置输入。

#### 部署预检

在部署机上将 `CHAT_MODELS`、`OV_CONF` 和 `JUDGE_MODELS` 分别指向 Chat、OV 和评分服务实际加载的 JSON 文件。将本提交的[评分提示词](../../../benchmark/office/evaluation/AI_REVIEW_PROMPT.md)挂载到评分容器，`JUDGE_PROMPT` 指向该挂载文件。每批为 `RECEIPT` 指定一个尚不存在的文件路径。

```bash
python -m benchmark.office.suites.benchmark preflight \
  --chat "$CHAT_MODELS" --ov "$OV_CONF" --judge "$JUDGE_MODELS" \
  --review-prompt "$JUDGE_PROMPT" --receipt "$RECEIPT"
```

预检核对 `chat_model`、`vlm`、`embedding.dense` 和评分提示词哈希。回执只保存公开配置和文件摘要。将回执只读挂载到 Chat 容器，容器内的 `RECEIPT` 指向挂载路径。评分密钥只保留在评分端。更换配置或镜像后重新预检。预检只核对文件，服务可用性和网关实际路由需另行确认。

#### 执行 H 和 Q

在 Chat 容器中执行 `run`，每次启动一轮。入口先核对回执和工具版本，再自动添加 `--validate-config`，为网页案例指定 `--case`，为 PPT 和资料生成指定 `--peer`。工具默认位于 `/opt/ov-tools/node_modules/.bin`，如需更改，在案例名前指定 `--tools`。其余执行参数放在案例名后。

以报工 H 为例，使用新用户和已准备的 H 工作区。`OV_KEY_FILE` 是 OV 密钥文件路径。

```bash
python -m benchmark.office.suites.benchmark run --receipt "$RECEIPT" timesheet \
  --phase H --mode current --user "$H_USER" --workspace "$H_WORKSPACE" \
  --registry "$REGISTRY" --chat-url "$CHAT_URL" --page-url "$PAGE_URL" \
  --ov-url "$OV_URL" --ov-key "$OV_KEY_FILE" --output "$H_OUTPUT"
```

1. **准备记忆**。每案使用独立空池，H 采用 `--mode current`。确认业务完成后提交归档，等待提取和索引就绪，记录并冻结记忆指纹。网页案例的 H 归档需单独提交。PPT 还需独立复核 H 产物，通过后记录 Run ID、案例契约指纹及证据路径，详见 [PPT 案例说明](../../../benchmark/office/cases/ppt_update/README.md)。
2. **执行对照**。按 B1、O1、O2、B2、B3、O3 顺序运行六轮 Q。B 使用 `--mode baseline`，O 使用 `--mode ordinary`。每轮新建会话和工作区。O 复用本案 H 用户和冻结记忆池。PPT 与资料生成按各自执行脚本要求传入记忆指纹和审核文件。
3. **核对结果**。统一入口只负责单轮执行，工作区准备、外部评分和异常补跑需单独安排。直接调用底层脚本仅添加 `--validate-config` 会跳过部署回执和工具版本检查。

### 4.2 证据采集与AI复核

runner创建带 `office-auto--案例名--H/Q` 标记的Session，标准Chat在工具结束和Run结束时采集证据。`/api/execution-profiles` 返回 `benchmark_evidence: true` 表示支持此能力。

- Chat数据目录的 `benchmark/<session_id>/<run_id>/` 保存 `manifest.json`、`snapshots.jsonl` 和按SHA-256去重的 `blobs/`，供核对原始文件版本及业务状态。
- runner通过 `GET /api/sessions/{session_id}/runs/{run_id}/benchmark/evidence` 保存 `evidence.json`，包含原始快照、案例参考、Run统计和证据目录位置。缺失文件或采集错误作为待复核证据保留。
- SSE、模型输入、工具参数与返回、最终答复、下载文件及回执随运行目录保存。完整Run耗时和实际模型usage继续由执行链路统计。
- 运行结束后，向AI提供正式Run清单、冻结任务及输入、证据目录和复核提示词。AI产出逐项复核账本和分案例报告，核对证据后形成最终验收结果。

每轮在输出目录核对以下文件。配置或轨迹检查未通过时，执行脚本返回非零退出码。保留证据并排查差异，不能仅凭 `result.json` 中的 `done` 判定样本有效。

| 文件 | 核对内容 |
|---|---|
| `session.json` | 创建会话时的实际配置快照 |
| `validation-config.json` | 任务发出前检查的期望配置、差异字段、业务预算和文件指纹 |
| `validation-trace.json` | 实际返回模型集合和首次模型输入的记忆注入检查 |

### 4.3 汇总AI复核材料

在部署的Chat容器中运行统一收集入口：

```bash
bash examples/deepagents_ov_context/scripts/container.sh run python -m \
  benchmark.office.evaluation.collect \
  --runs /opt/openviking/result/ppt/pair-{1,2,3}/Q-{baseline,memory} \
  --chat-data /data/chat --output /opt/openviking/result/ai-review/ppt
```

目录中包含AI提示词、正式Run清单、实际任务、模型及工具轨迹、冻结参考、文件版本和输入／产物。将整份目录交给AI，从根目录 `README.md` 开始。`issues.json`列出缺失或损坏证据，脚本保留失败Run。归档目录映射及输出结构见[材料汇总说明](../../../benchmark/office/evaluation/README.md#一条命令汇总材料)。

独立评分按公共配置中的 `judge` 参数执行。评分后将 `RUN_DIR` 指向保存 `result.json` 的单轮目录，`SCORE_JSON` 指向该轮评分回执。

```bash
python -m benchmark.office.suites.benchmark check-review --run "$RUN_DIR" --review "$SCORE_JSON"
```

检查将回执中的 `run_id`、`model` 和 `prompt_sha256` 与生成记录、预期返回模型和评分提示词哈希比对。若模型服务升级导致返回名变化，先核实路由，再更新配置并重新预检。随后按[单轮评分规则](../../../benchmark/office/evaluation/README.md#单轮评分校验)检查时点、状态和计分。命令输出已通过分数、上界及待核定数。校验失败时保留原始响应，复核同一轮证据后另存修正回执，再执行校验。

### 4.4 性能汇总

原生组和普通记忆组各取三轮有效 Q。Run 异常终止时保留原始证据，使用相同配置、新会话和新工作区补跑，普通记忆组复用冻结的 H 记忆池。用首次正常结束的补跑替换异常轮，记录两个 Run ID。正常结束的超预算交付和业务失分仍计入统计。

以 PPT 为例，将选定的六轮目录传给汇总脚本。

```bash
python -m benchmark.office.suites.common.report \
  --runs result/ppt/pair-1/Q-baseline result/ppt/pair-2/Q-baseline result/ppt/pair-3/Q-baseline \
         result/ppt/pair-1/Q-memory result/ppt/pair-2/Q-memory result/ppt/pair-3/Q-memory \
  --output result/ppt/performance.json
```

脚本检查轮次独立性、案例预算、模型和输入条件，输出完整耗时、Agent 与 OV 的模型用量和变化百分比。未采集的 OV 用量留空。质量得分、分步完成时点和累计时延取自 AI 复核账本。

### 4.5 验收标准

每轮满分 6 分，每组三轮满分 18 分。按[评分提示词](../../../benchmark/office/evaluation/AI_REVIEW_PROMPT.md)逐项核验内容、完成时点和交付条件，引用快照行号、调用 ID 和产物内容。若只有预算后的观测上界，无法证明预算内是否完成，则标记为待核定。

以原生组为基准，按未舍入的数据逐案比较。三项指标均达成时，该案例达标。

| 指标 | 判定规则 |
|---|---|
| 完整耗时 | 普通记忆组平均耗时增幅不超过 20% |
| Q 轮总 Token | 合计 Agent 与 OV 内部模型用量，平均降幅至少 10% 为基本目标，至少 30% 为挑战目标 |
| 预算内成功率 | 提升至少 10 个百分点为基本目标，至少 15 个百分点为挑战目标。普通记忆组满分即达成成功率目标，提升仍按实际差值记录。两组均满分时提升为 0 个百分点 |

## 5. 执行记录

真实测试会创建新 Session 并消耗模型及 Embedding 用量。每次使用独立输出目录；失败、超时与召回降级样本保留，调整配置后重新执行并分别记录。

报告、实际模型输入、SSE、SQLite、下载文件和日志保存在挂载的数据目录，作为本地证据管理。功能正确、业务成功、耗时、估算 Token 与模型 usage 分别统计。容器构建通过、离线测试通过和真实服务验收通过分别记录。
