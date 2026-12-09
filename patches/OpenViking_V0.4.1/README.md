# OpenViking 0.4.1 补丁

本补丁包基于 OpenViking 官方 `v0.4.1`，交付上下文集成所需的 OpenViking 库、原生 HTTP SDK、配套存储实现和构建依赖。接收方可校验交付文件并重建用于部署的源码，维护者可按本文流程审计和导出新版补丁。

## 基线与范围

基线为官方 `v0.4.1` 提交 `740b7fcbe7890f442fa8b7ad775d74ae1bc6b084`。`manifest.json` 记录补丁分组、交付源码 tree 与开发来源，`SOURCE_COMMIT` 记录开发提交，`SHA256SUMS` 覆盖交付文件。

`context-integration` 包含 OpenViking 库、原生 HTTP SDK、配套存储实现和构建依赖。导出规则显式选择 `openviking/`、`openviking_cli/`、`src/`、RAGFS 及构建文件（含 `Dockerfile.ov` 和专用构建忽略文件）；内部示例、办公案例、开发测试和设计资料由 `excluded_paths` 排除。未分类改动使审计失败。

开发提交的完整 tree 记为 `development_tree`；实际交付的“官方基线＋公开改动”记为 `source_tree`。校验和源码重建均以 `source_tree` 为准。

## 接收方：准备源码

Python 3.10+ 和 Git 即可运行，从本交付仓库根目录执行：

```bash
python3 patches/OpenViking_V0.4.1/patch_manager.py verify
python3 patches/OpenViking_V0.4.1/prepare_source.py \
  --feature-set full-default --output-dir ../openviking-source
```

- `--feature-set full-default` 选择 `manifest.json` 中的 `full-default` 补丁组合，包含本包的全部补丁分组。省略时也使用该组合。
- `--output-dir ../openviking-source` 指定重建后的源码目录。示例路径位于当前目录的上一级，目标目录必须尚不存在。

直接运行 `verify` 只校验交付文件的完整性。`prepare_source.py` 下载固定 tag，核对基线后应用补丁，并验证交付 tree。源码目录的 HEAD 为官方基线，补丁处于 Git 暂存区。`.git/openviking-patches.json` 保存来源回执。

已有包含基线对象的本地源码库时，可复用 Git 对象：

```bash
python3 patches/OpenViking_V0.4.1/patch_manager.py verify --source-tree ../ov-dev
python3 patches/OpenViking_V0.4.1/prepare_source.py \
  --source-tree ../ov-dev --feature-set full-default --output-dir ../openviking-source
```

`--source-tree ../ov-dev` 指定包含官方基线提交的本地 Git 仓库。`verify` 使用该仓库在临时 worktree 中试应用补丁并校验交付 tree。`prepare_source.py` 从该仓库获取基线，输出目录必须位于该仓库之外。

服务部署见[部署指南](../../docs/zh/OpenViking_V0.4.1/deployment_guide.md)。

## 维护者：导出新版本

来源源码工作区保持干净，包含官方基线对象；显式指定已提交的开发版本：

```bash
python3 patches/OpenViking_V0.4.1/patch_manager.py audit \
  --source-tree ../ov-dev --source-ref HEAD
python3 patches/OpenViking_V0.4.1/patch_manager.py generate \
  --source-tree ../ov-dev --source-ref HEAD --output-dir ../ov-release-0.4.1
```

- `--source-tree ../ov-dev` 指定用于审计和导出补丁的本地开发仓库。
- `--source-ref HEAD` 指定要与官方基线比较的开发提交。默认使用 `HEAD`，也可传入能解析到提交的分支名、标签或提交哈希。
- `--output-dir ../ov-release-0.4.1` 指定补丁包的输出目录。目标必须尚不存在，且位于开发仓库之外。

`generate` 在新目录生成补丁、来源记录及校验值，校验所有 Profile 并核对公开源码 tree。将验证后的版本交付文件更新至本目录，保留 `tests/` 工具测试。

```bash
python3 patches/OpenViking_V0.4.1/patch_manager.py checksums
python3 patches/OpenViking_V0.4.1/patch_manager.py verify
python3 -m unittest discover -s patches/OpenViking_V0.4.1/tests -v
```
