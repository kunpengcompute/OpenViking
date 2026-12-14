# 邮件正文导出

案例 ID 为 `mail`。本案例自带 [H 提示词](../../tasks/mail/H.md)、[Q 提示词](../../tasks/mail/Q.md)、[H 邮箱夹具](../../datasets/mail/H.json)、[Q 邮箱夹具](../../datasets/mail/Q.json)、[执行档](execution.json)和[验收配置](spec.json)。H 有三个目标，Q 有六个目标，每阶段各 64 封合成邮件。Q 要求六份邮件交付后集中检查一次清单和下载链接，仅复查有缺件、截断或内容不符的邮件。

运行使用公共办公测试台、Roundcube、Dovecot、Chat 和 OV。普通记忆 Q 以 `full` 详情召回并关闭记忆提取。H 和普通记忆 Q 共用 `office-mail-agent` 与同一个 `--user`，每轮使用独立的邮箱和 workspace。

## 准备工作区

以下命令在仓库根目录执行，使用[部署指南](../../../../examples/deepagents_ov_context/docs/DEPLOYMENT.md)中的案例服务和默认端口。重复执行时为每轮分配新 workspace。

从只包含本案例和公共办公运行时的源码构建 Chat 镜像时，使用 `container.sh build --build-arg OV_OFFICE_CASE=mail` 校验本案例资源。

```bash
container=examples/deepagents_ov_context/scripts/container.sh
bash "$container" cases case-data check --case mail
workspaces=(mail-h mail-q-native mail-q-ov)
for workspace in "${workspaces[@]}"; do
  bash "$container" cases case-data mail-account \
    --mail-root /data/cases/mailbox --namespace "$workspace" \
    --output "/data/cases/admin/$workspace-mail.local.json"
done
for workspace in "${workspaces[@]}"; do
  phase=Q
  if [ "$workspace" = mail-h ]; then phase=H; fi
  bash "$container" cases case-data prepare \
    --case mail --phase "$phase" --namespace "$workspace" \
    --registry /data/cases/registry --page-url http://127.0.0.1:19482 \
    --mail-settings "/data/cases/admin/$workspace-mail.local.json" \
    --output "/data/cases/admin/$workspace-reference.json"
done
```

## 执行 H 和 Q

```bash
bash "$container" cases python -m benchmark.office.suites.run --case mail \
  --phase H --mode current --workspace mail-h \
  --user mail-memory --registry /data/cases/registry \
  --chat-url http://127.0.0.1:1934 --page-url http://127.0.0.1:19482
```

在 Chat 中确认 H 的三份正文正确交付，完成记忆提取并验证可检索后，再执行普通记忆 Q。可在 `trace.json` 核对首个模型输入实际召回的 H 记忆。

```bash
bash "$container" cases python -m benchmark.office.suites.run --case mail \
  --phase Q --mode ordinary --workspace mail-q-ov \
  --user mail-memory --registry /data/cases/registry \
  --chat-url http://127.0.0.1:1934 --page-url http://127.0.0.1:19482

bash "$container" cases python -m benchmark.office.suites.run --case mail \
  --phase Q --mode baseline --workspace mail-q-native \
  --registry /data/cases/registry \
  --chat-url http://127.0.0.1:1934 --page-url http://127.0.0.1:19482
```

## 离线验收

把 `run_dir` 设置为执行命令输出的 `Evidence:` 路径。每份下载件按完整正文核验，允许在正文前附上准确主题。Q 的验收预算为 550 秒，通过下载件哈希在发布快照中定位最终版本。报告同时记录六份正确的 `output/` 文件写齐和六份下载件发布的时点。

```bash
bash "$container" cases python -m benchmark.office.suites.mail.review \
  --run "$run_dir" --chat-data /data/chat
```
