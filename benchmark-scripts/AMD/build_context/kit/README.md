# kit —— OpenViking 0.5.0 容器化评测套件目录

本目录是 **OpenViking v0.5.0 容器化基准评测包**的数据与套件部分，镜像构建时
由 `build_context/Dockerfile` 直接 COPY 到镜像内 `/opt/ov-test/x86_test/kit`，
供评测容器使用。

| 子目录 / 文件 | 用途 |
| --- | --- |
| `data/locomo10.json` | LoCoMo sample0 数据集（19 session / 61 commit / 152 题） |
| `harness/` | 打点采集、检索遥测、QA、AGFS 汇总、报告生成等 harness 脚本 |
| `benchmark/` | 评测配置（locomo / openviking） |
| `assets/tiktoken/` | 离线分词器资源（随包内置，避免构建时联网下载） |
| `package.env` | 包元信息（平台 / 架构 / 默认 NUMA 节点 / 源码 commit），容器运行时只读挂载为 `/kit_config/package.env` |
| `result/` | 运行期输出目录 |

镜像构建用的依赖清单在上一级 `build_context/requirements.lock`。

## 怎么跑

**不要在“本目录”里执行任何脚本。** 评测入口是包根目录的一键脚本：

```bash
cd <包目录>
bash run_all.sh
```

填写 API Key、构建镜像、绑核评测、报告生成的完整说明见包根目录《脚本说明.md》
（使用指南、目录结构与脚本细节）。
