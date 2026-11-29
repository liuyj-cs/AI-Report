---
name: ai-daily-report
description: 生成 AI 行业晨报或周报（v2.0）。聚焦前沿模型与算力性价比、团队协作与云端 Agent、Super Agent、Personal Agent、编程 Agent 及工程底座实践。同步归档 JSON/HTML/Markdown 并支持邮件投递与授权钉钉同步。Trigger when 用户说"生成今天的 AI 日报"、"跑一下 /ai-daily"、"生成本周 AI 周报"、"跑一下 /ai-weekly"、"dry run 跑一下日报"。
---

# AI 晨报 / 周报 Skill (v2.0)

## 触发与运行模式

- **日报**：`/ai-daily`、「生成今天的 AI 日报」、「跑日报」
- **周报**：`/ai-weekly`、「生成本周 AI 周报」、「跑周报」
- **演练 / 本地归档**：
  - 「dry run / 演练」→ 加 `--dry-run`（仅在 `cache/` 生成 `preview.{html,md}`，不覆盖归档、不发邮件、不发钉钉）
  - 「仅生成不发信」→ 加 `--no-email`（校验并归档三件套到 `reports/`，跳过 SMTP）

---

## 日报工作流（5 步）

### Step 1：锁定时间窗口（`init-daily`）
```bash
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py init-daily --date {YYYY-MM-DD} --now {ISO8601}
```
- 生成或复用 `cache/{date}/manifest.json`：若有前一日记录则接续其 `window.end` 为半开区间 `(prev_end, now]`，否则默认 `[昨日 07:00, now]`（`Asia/Shanghai`）。
- 若输出包含 `DELIVERY_ALERT`（昨日发信失败/未知），先向用户说明或按提示检查 `cache/delivery_state/daily/{yesterday}/send_state.json`。

### Step 2：批量预抓取并通读候选项（`prefetch-daily`）
```bash
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py prefetch-daily --date {YYYY-MM-DD}
```
- 并发抓取 `sources/whitelist.yaml` 中的 RSS、GitHub Releases、HuggingFace 组织、AI HOT v1 分页 API、HN Top 50、OpenRouter 定价 API 与 Changelog 网页，并自动计算 `hard_data_delta.json`。
- **完整通读 `cache/{date}/prefetch_digest.md`**，逐组浏览所有抓取到的标题与摘要（不要只看聚合前几条）。

### Step 3：补充检索与一跳官方核实
1. 对 `prefetch_digest.md` 第七节列出的**覆盖不全 / 空壳 / `search_only` 源**（如 Dust、Superconductor、Factory、Ramp Inspect、Manus、国内企业办公 Agent 等），使用你的搜索能力执行对应 `fallback_query`。
2. 逐组执行第八节的 **4 组开放搜索词**，补齐白名单之外的高价值新品与安全/政策动态。
3. **一跳核实原则**：若某条高信号线索仅来自媒体或社交帖（如 AI HOT / HN / 新闻稿），先顺链接追一跳官网公告、Changelog 或 GitHub Release 核实精确版本号、发布时间与真实约束，再决定是否收录。

### Step 4：编辑筛选与撰写 `cache/{date}/report.json`
对照 `sources/profile.yaml` 的双主轴做编辑判断，严格遵守 `schemas/daily_v2.schema.json`（`version: "2.0"`）：

1. **硬约束（脚本强制校验）**：
   - `models.items`、`agents.tracks.*`、`signals_takeaways.policy_security` 的 `published_at` 必须落在锁定窗口内；仅日期且压在窗口边界的条目若查不到精确时刻，放入 `watchlist`，禁止补造午夜 `00:00:00`。
   - 所有 `source_url` / `ref_url` 必须为真实可点 `http(s)://` 链接；报告内 `dedup_key` 唯一。
   - `models.market_deltas` 中 `kind="delta"` 必须精确对应 `hard_data_delta.json` 中 `status="changed"` 的记录；无基线只能写 `kind="snapshot"`，严禁无基线写“上升/下降”。
   - `infra_practice` 可放宽至 14 天内新近工程文章或高星项目；`interviews` 可放宽至 21 天内首次发现的重要访谈。

2. **编辑品味与结构纪律（不硬凑、不复读）**：
   - **今日核心判断（`highlights`，1–4 条）**：每条一句话讲透「事实数字 + 变化本质 + 对我们的意义」；平淡日写 1–2 条即可。
   - **一、模型与算力定价（`models`）**：
     - 一线主力或高性价比黑马模型且有完整对比数据时设 `tier="major"`，附精炼 `benchmarks` 表（3–6 项核心指标 + 真实对照 + 测试口径与定价）；一般更新或纯开源权重/调价用 `tier="brief"` 写清楚要点即可，不写无数据的长篇免责废话。
   - **二、Agent 产品演进（`agents.tracks` 4 条赛道）**：
     - `team_cloud`（团队协作与云端 Agent）：多人同会话、共享工作区、定时/异步沙箱、权限与凭据隔离、离职交接、团队额度共池；
     - `super_agent`（Super Agent · 长任务工作台）：跨浏览器/文件/代码端到端交付、检查点恢复与验收机制；
     - `personal_agent`（Personal Agent · 个人助手）：跨渠道持久助手、个人记忆、端侧/桌面代办；
     - `coding_agent`（编程与研发 Agent）：CLI / IDE / 仓库审查与自动修复工作流；
     - **过滤噪声**：与上述主轴无关的纯医疗、法律、生活预约等新闻直接丢弃；同类小补丁（如仅增删模型 ID）除非影响核心路由，否则不入正文。
   - **三、Agent 底座、记忆与工程实践（`infra_practice`）**：云沙箱/Runtime、团队与个人记忆、MCP/A2A/可观测性、一线工程博客与高星新仓（若出现在 `cache/seen_repos.json` 30 天记录内，仅在确有重大新版本时保留）。
   - **四、风险合规、观点与可试启示（`signals_takeaways`）**：政策与高危安全漏洞、高价值负责人访谈要点（直接内嵌卡片，不另发独立邮件）、以及 0–4 条真正可执行的启示（`try` / `adopt_idea` / `monitor` / `guard`），禁止把同一件事在导读、正文、启示之间车轱辘复读。
   - **空板块与 `watchlist`**：空板块和空赛道保留空数组 `[]`，渲染器会自动隐藏；仅确有高关注但暂缺一手实锤的线索放进 `watchlist`（0–4 条）。

### Step 5：校验、渲染归档、交付（`finalize-daily`）
```bash
# 1) 演练自检（强烈建议先跑）
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date {YYYY-MM-DD} --dry-run

# 2) 仅归档不发信，或正式发信
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date {YYYY-MM-DD} --no-email
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date {YYYY-MM-DD} --env .env
```
- 正式归档同步生成 `reports/daily/{date}.json`、`reports/daily/{date}.html`、`reports/daily/{date}.md`。
- **钉钉同步**：仅当运行在已授权的每日晨报任务（或用户明确要求同步钉钉）且 `finalize-daily` 校验通过后，按 [钉钉同步工作流](workflows/dingtalk-daily.md) 将原生 `reports/daily/{date}.md` 发布到「AI晨报」对应 `YYYY-MM` 月份目录并回读验证。

---

## 周报工作流（4 步，漏斗精选 Top 8–12）

1. **初始化周报窗口**：
   ```bash
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py init-weekly --end-date {YYYY-MM-DD} --now {ISO8601}
   ```
   读入 `cache/weekly/{end_date}/manifest.json` 列出的 7 日素材（优先 `.json`，缺 JSON 时降级参考已有 `.md`）。若存在缺失日，按需用少量周级搜索补查重大遗漏，不在周报里补跑 5 天完整日报流水。
2. **漏斗精选（严控变成 7 日流水账）**：
   - 从本周 30–50 条日常动态中筛选 **8–12 个真正改变认知、选型或产品设计的关键变化**（稀薄周允许少于 8 条）。
   - 撰写 `cache/weekly/{end_date}/report.json`（`version: "2.0"`，遵循 `schemas/weekly_v2.schema.json`）：
     - `weekly_themes`（1–4 条）：跨多日多产品的共性主线判断；
     - `models_update`：按能力梯队/路由影响归纳本周真正重要的模型变化；
     - `agent_tracks`：按 4 大赛道 + 工程底座提炼本周演进趋势与关键产品变化；
     - `deep_reads`（0–3 篇）：直接挑选本周最有工程启发的一篇长文、开源项目或架构实践做深读拆解；
     - `next_week_focus`：本周重要风险汇总与下周 1–4 条清晰可试动作。
3. **校验与交付**：
   ```bash
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-weekly --end-date {YYYY-MM-DD} --dry-run
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-weekly --end-date {YYYY-MM-DD} --env .env
   ```
   同步归档 `reports/weekly/{end_date}.{json,html,md}`。
   - **钉钉同步**：仅当运行在已授权的每周周报任务（或用户明确要求同步钉钉）且 `finalize-weekly` 校验通过后，按 [周报钉钉同步工作流](workflows/dingtalk-weekly.md) 将原生 `reports/weekly/{end_date}.md` 发布到「AI晨报」对应 `YYYY-MM`（按 `week_end` 归属）月份目录并回读验证。

---

## 终端汇报格式

运行结束后向用户输出简明摘要：
1. **日期 / 周期** 与核心判断（`highlights` / `weekly_themes`）；
2. 各非空板块的关键条目标题与结论（空板块不列）；
3. 产物路径（可点击 `.html` 与 `.md` 绝对路径）、邮件投递结果与钉钉文档链接（如触发）。
