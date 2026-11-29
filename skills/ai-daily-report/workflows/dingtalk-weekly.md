# 每周周报同步到钉钉在线文档

此工作流仅用于已获用户明确授权的每周定时任务或用户当次明确请求同步钉钉的场景。手动调试与 dry-run 不会自动触发钉钉发布。

## 目标与标题

- 根目录：`https://alidocs.dingtalk.com/i/nodes/ZX6GRezwJl7K2zywfjXAYlM7VdqbropQ`
- 已核验名称：`AI晨报`
- 根目录 nodeId：`ZX6GRezwJl7K2zywfjXAYlM7VdqbropQ`
- workspaceId：`O2RXDP2y3q6gyXZj`
- 目标路径：`AI晨报/{YYYY-MM}/AI 周报 · {week_start} ~ {week_end}`（与日报同目录；月份目录按 `week_end` 的 Asia/Shanghai `YYYY-MM` 自动查找或新建）
- 文档标题：`AI 周报 · {week_start} ~ {week_end}`，权限继承目标目录，不新加成员，不另发群消息。

## 前置与正文准备

1. 阅读 `/Users/liuyingjie/.gemini/config/skills/dws/SKILL.md` 及 doc URL 分流、创建和回读说明。只用 `dws` 操作钉钉，每条命令加 `--format json`，不打印认证信息。
2. 必须先完成 `finalize-weekly`（通过结构与周期校验并已归档 `reports/weekly/{end_date}.{json,html,md}`）。邮件投递结果与钉钉同步结果互相独立；若仅邮件失败而本地正文校验与归档已成功，仍可执行钉钉同步。
3. 创建独立周报钉钉目录 `reports/dingtalk/weekly/{end_date}/`（避免与同日日报台账 `reports/dingtalk/{date}/` 冲突），直接复制已通过校验的原生 Markdown 成品 `reports/weekly/{end_date}.md` 到 `reports/dingtalk/weekly/{end_date}/report.md`（无需再经过 HTML 反向转换）。

## 目标确认与同周去重

4. 验证根目录：`dws doc info --node ZX6GRezwJl7K2zywfjXAYlM7VdqbropQ --format json`，确认 `nodeType=folder`、workspaceId 为 `O2RXDP2y3q6gyXZj`。
5. 列出根目录子节点：`dws drive list --workspace O2RXDP2y3q6gyXZj --folder ZX6GRezwJl7K2zywfjXAYlM7VdqbropQ --limit 30 --format json`（按 `hasMore / nextCursor` 翻完），查找唯一 `{YYYY-MM}` 月份文件夹（按 `week_end` 归属）；不存在时执行：
   `dws wiki node create --workspace O2RXDP2y3q6gyXZj --folder ZX6GRezwJl7K2zywfjXAYlM7VdqbropQ --name "{YYYY-MM}" --type folder --format json`
   并用 `dws doc info` 核实真实 `month_folder_node_id`。`reports/dingtalk/folders.json` 仅作缓存参考，不替代实时核对。
6. 检查 `reports/dingtalk/weekly/{end_date}/publication.json` 与 `dws drive list --workspace O2RXDP2y3q6gyXZj --folder <month_folder_node_id>`（按 `hasMore / nextCursor` 翻完）：
   - 若已存在唯一同名文档（`AI 周报 · {week_start} ~ {week_end}`）：禁止仅凭标题复用并直接标为 `verified`。必须先按第 8 步对已有 `nodeId` 读取 `doc info` / `read` / `block list`，并按第 9 步用**当前版** `reports/weekly/{end_date}.html` 与 `reports/dingtalk/weekly/{end_date}/report.md` 运行 `validate_dingtalk.py`（同时核对与当前归档 HTML/MD SHA-256）；仅当校验全部通过时，才可复用链接并将 `publication.json` 更新为 `verified`。若内容与本版不一致或校验失败，保留原在线文档与此前已验证哈希，在台账记录 `revision_mismatch` 并向用户如实报告旧文档链接及未同步的本地新版；
   - 若存在多篇同名或部分写入冲突：保留现场并向用户报告差异。

## 创建与验收

7. 不存在同周同名文档时，先写 `reports/dingtalk/weekly/{end_date}/publication.json`（状态 `creating`，记录类型 `weekly`、`week_start`、`week_end`、根目录、月份目录、workspaceId、本地 HTML/MD SHA-256），再执行一次：
   `dws doc create --name "AI 周报 · {week_start} ~ {week_end}" --folder <month_folder_node_id> --workspace O2RXDP2y3q6gyXZj --content-file reports/dingtalk/weekly/{end_date}/report.md --format json`
   保存回执并更新状态为 `created_unverified`。
8. 执行回读并保存：
   - `dws doc info --node <nodeId> --format json` → `reports/dingtalk/weekly/{end_date}/info_after.json`（确认 `ALIDOC / adoc`、父目录与空间一致）
   - `dws doc read --node <nodeId> --format json` → `reports/dingtalk/weekly/{end_date}/read_after.json`
   - `dws doc block list --node <nodeId> --format json` → `reports/dingtalk/weekly/{end_date}/blocks_after.json`
9. 运行确定性回读校验（验证 H1–H4 标题大纲、完整表格单元格与 `<`/`>` 比较符零损失）：
   ```bash
   .venv/bin/python skills/ai-daily-report/scripts/validate_dingtalk.py \
     reports/weekly/{end_date}.html \
     reports/dingtalk/weekly/{end_date}/blocks_after.json \
     reports/dingtalk/weekly/{end_date}/report.md \
     reports/dingtalk/weekly/{end_date}/read_after.json
   ```
   校验通过后才将 `publication.json` 更新为 `verified` 并输出可点击文档链接；失败则保留 `created_unverified` 现场并如实报告。
