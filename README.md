# 鲲鹏OpenViking

## 项目简介
 
### 简介
 
基于OpenViking的Agent上下文与长期记忆扩展，支持DeepAgents接入。
 
## 功能与版本
 
| 版本 | 功能 | 使用资料 |
|---|---|---|
| OpenViking 0.4.1 | DeepAgents上下文与长期记忆管理 | [特性说明](docs/zh/OpenViking_V0.4.1/deepagents_context_management.md)、[版本说明](docs/zh/OpenViking_V0.4.1/release_notes.md)、[部署指南](docs/zh/OpenViking_V0.4.1/deployment_guide.md)、[Quick Start](docs/zh/OpenViking_V0.4.1/quick_start.md) |
| OpenViking v0.5.0 | CacheFS查询缓存 | [特性介绍](docs/zh/OpenViking_V0.5.0/cachefs/feature_introduction.md)、[最佳实践](docs/zh/OpenViking_V0.5.0/cachefs/best_practices.md) |
| OpenViking v0.5.0 | 记忆提取 | [特性介绍](docs/zh/OpenViking_V0.5.0/extraction/feature_introduction.md)、[最佳实践](docs/zh/OpenViking_V0.5.0/extraction/best_practices.md) |
| OpenViking v0.5.0 | 鲲鹏950记忆读写路径优化（POC） | [特性介绍](docs/zh/OpenViking_V0.5.0_POC/feature_introduction.md)、[最佳实践](docs/zh/OpenViking_V0.5.0_POC/best_practices.md) |
 
## 目录结构
 
```text
OpenViking/
├── README.md                                    # 项目与资料入口
├── LICENSE                                      # 文档许可证
├── docs/zh/
│   ├── OpenViking_V0.4.1/
│   │   ├── LICENSE                              # 文档许可证
│   │   ├── deepagents_context_management.md     # DeepAgents接入与特性说明
│   │   ├── deployment_guide.md                  # OV服务部署
│   │   ├── quick_start.md                       # DeepAgents接入与运行
│   │   └── release_notes.md                     # 版本配套、更新与使用限制
│   ├── OpenViking_V0.5.0/             
│   │   ├── cachefs                    
│   │   │   ├── best_practice.md                 # OpenViking文件系统缓存最佳实践
│   │   │   └── feature_introduction.md          # RAGFS缓存特性说明
│   │   └── extraction                   
│   │       ├── best_practice.md                 # OpenViking记忆抽取优化最佳实践
│   │       └── feature_introduction.md          # 确定性记忆抽取与证据融合检索特性说明
│   └── OpenViking_V0.5.0_POC/             
│       ├── best_practice.md                     # OpenViking v0.5.0鲲鹏950 POC评测最佳实践       
│       └── feature_introduction.md              # 鲲鹏950记忆读写路径优化（POC）特性说明
└── patches/
    ├── OpenViking_V0.4.1/                       # 版本补丁、清单与管理工具
    ├── OpenViking_V0.5.0/                       # CacheFS查询缓存以及记忆抽取补丁
    └── OpenViking_V0.5.0_POC/                   # 鲲鹏950记忆读写路径优化（POC）补丁
```
 
v0.4.1补丁以官方v0.4.1为固定基线，使用[补丁工具说明](patches/OpenViking_V0.4.1/README.md)中的命令校验、生成和准备源码。
 
## 快速入门
 
通过Python直接调用DeepAgents，完成消息写入、同Session的checkpoint恢复，以及新Session的记忆召回，具体请参见《[快速入门](./docs/zh/OpenViking_V0.4.1/quick_start.md)》。
 
## 文档
 
|资源名称|资源简介|
|--|--|
|《[OpenViking v0.4.1部署指南](docs/zh/OpenViking_V0.4.1/deployment_guide.md)》|提供OpenViking v0.4.1服务及DeepAgents接入所需运行环境的部署方法。|
|《[版本说明书](docs/zh/OpenViking_V0.4.1/release_notes.md)》|提供OpenViking v0.4.1每个发布版本的基础信息和特性更新信息。|
|《[DeepAgents Quick Start](docs/zh/OpenViking_V0.4.1/quick_start.md)》|提供OpenViking v0.4.1通过Python直接调用DeepAgents，完成消息写入、同Session的checkpoint恢复，以及新Session的记忆召回的快速入门指导。|
|《[OpenViking接入DeepAgents实现上下文管理](docs/zh/OpenViking_V0.4.1/deepagents_context_management.md)》|提供`OpenVikingContextMiddleware` 通过LangChain异步Middleware Hook接入DeepAgents的说明。|
|《[OpenViking文件系统缓存最佳实践](docs/zh/OpenViking_V0.5.0/cachefs/best_practices.md)》|提供从OpenViking **v0.5.0 官方基线**应用CacheFS特性补丁的最佳实践。|
|《[RAGFS缓存](docs/zh/OpenViking_V0.5.0/cachefs/feature_introduction.md)》|提供RAGFS缓存的特性介绍。|
|《[OpenViking记忆抽取优化最佳实践](docs/zh/OpenViking_V0.5.0/extraction/best_practices.md)》|提供从OpenViking **v0.5.0官方基线**应用记忆抽取优化补丁，启用确定性抽取、原文证据融合检索及来源生命周期管理，并通过LoCoMo对照测试检查问答正确率和Token消耗的最佳实践。|
|《[确定性记忆抽取与证据融合检索](docs/zh/OpenViking_V0.5.0/extraction/feature_introduction.md)》|提供确定性记忆抽取、原文证据融合及来源生命周期管理的特性介绍。|
|《[OpenViking v0.5.0鲲鹏950 POC评测最佳实践](docs/zh/OpenViking_V0.5.0_POC/best_practices.md)》|提供使用两套评测套件，在鲲鹏950（aarch64）与AMD（x86\_64）上完成OpenViking v0.5.0的LoCoMo容器化评测，包括部署、运行、判题、指标口径与报告位置的最佳实践。|
|《[OpenViking文件系统缓存最佳实践](docs/zh/OpenViking_V0.5.0_POC/feature_introduction.md)》|提供OpenViking v0.5.0 在鲲鹏950（aarch64）上的记忆读写路径优化的特性指南。|
 
## 免责声明
 
**致OpenViking使用者**
 
- 本软件仅供调试和开发之用，使用者需自行承担使用风险，并理解以下内容：
 
    - 此代码仓计划参与OpenSSL/Tongsuo/BoringSSL/Lz4/Zlib/Gzip/Zstd/Snappy软件开源，仅作OpenSSL/Tongsuo/BoringSSL/Lz4/Zlib/Gzip/Zstd/Snappy功能扩展或性能提升，编码风格遵照原生开源软件，继承原生开源软件安全设计，不破坏原生开源软件设计及编码风格和方式，软件的任何漏洞与安全问题，均由相应的上游社区根据其漏洞和安全响应机制解决。请密切关注上游社区发布的通知和版本更新。鲲鹏计算社区对软件的漏洞及安全问题不承担任何责任。
    - 数据处理及删除：用户在使用本软件过程中产生的数据属于用户责任范畴。建议用户在使用完毕后及时删除相关数据，以防信息泄露。
    - 数据保密与传播：使用者了解并同意不得将通过本软件产生的数据随意外发或传播。对于由此产生的信息泄露、数据泄露或其他不良后果，本软件及其开发者概不负责。
    - 用户输入安全性：用户需自行保证输入的命令行的安全性，并承担因输入不当而导致的任何安全风险或损失。对于输入命令行不当所导致的问题，本软件及其开发者概不负责。
 
- 免责声明范围：本免责声明适用于所有使用本软件的个人或实体。使用本软件即表示您同意并接受本声明的内容，并愿意承担因使用该功能而产生的风险和责任，如有异议请停止使用本软件。
- 在使用本软件之前，请**谨慎阅读并理解以上免责声明的内容**。对于使用本软件所产生的任何问题或疑问，请及时联系开发者。
 
## 贡献声明
 
欢迎大家为社区做贡献，如果使用过程中有任何问题/建议，或者需要反馈特性需求和bug报告，可以提交issues联系我们，具体贡献方法可参考[贡献指南](https://gitcode.com/boostkit/community/blob/master/docs/contributor/contributing.md)。同时也欢迎大家在[讨论专区](https://gitcode.com/boostkit/community/discussions)展开讨论交流。感谢您的支持。
 
## 建议与交流
 
欢迎大家为社区做贡献。如果有任何疑问或建议，请提交[Issues](https://gitcode.com/boostkit/community/blob/master/docs/contributor/issue-submit.md)，我们会尽快回复。感谢您的支持。
 
## 许可证书
 
本项目采用GNU Affero General Public License v3，具体请参见[LICENSE](./LICENSE)文件
目录下的文档适用CC-BY 4.0许可证，具体请参见[LICENSE](./docs/LICENSE)
 
## 修订记录
 
|文档版本| 发布日期   | 修改说明         |
|----------| ---------- | ---------------- |
|01| 2026-12-30 | 第一次正式发布。 |
