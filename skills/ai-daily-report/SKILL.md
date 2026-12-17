---
name: ai-daily-report
description: 生成 AI 行业晨报或周报（v2.0）。首要聚焦云端与团队协作 Agent、Super Agent、Personal Agent（含大厂、标杆创业与初创黑马）及工程底座，稳态跟踪中美前沿模型与 Token 路由定价。同步归档 JSON/HTML/Markdown 并支持邮件投递与授权钉钉同步。Trigger when 用户说"生成今天的 AI 日报"、"跑一下 /ai-daily"、"生成本周 AI 周报"、"跑一下 /ai-weekly"、"dry run 跑一下日报"。
---

# AI 晨报 / 周报 Skill (v2.0)

## 触发与运行模式

- **日报（5 分钟高信噪比增量雷达）**：`/ai-daily`、「生成今天的 AI 日报」、「跑日报」
- **周报（15 分钟产品战略与提效内参）**：`/ai-weekly`、「生成本周 AI 周报」、「跑周报」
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

### Step 2：批量预抓取并审阅分级摘要（`prefetch-daily`）
```bash
.venv/bin/python skills/ai-daily-report/scripts/report_runner.py prefetch-daily --date {YYYY-MM-DD}
```
- 并发抓取 `sources/whitelist.yaml` 中的 RSS、Markdown Changelog、GitHub Releases（自动过滤每日 canary/nightly 构建标签）、HuggingFace 组织、AI HOT 分页 API、HN Top 50、HN Show HN、OpenRouter 核心路由模型池报价与网页更新源，并自动生成 `hard_data_delta.json`。
- 若当日 `reports/daily/{date}.json` 已正式归档，脚本默认拒绝覆盖证据；确需重抓对比时加 `--force`（会另存到 `cache/{date}/reprefetch-*/` 子目录，不破坏已归档快照与差分）。
- **逐级通读 `cache/{date}/prefetch_digest.md`**：先读「直连官方源窗口内命中」「聚合与社区线索（非一手首发时刻）」与「近 7 日日期候选、14 日工程长文与榜单新锐」，对照「近期已报道索引」排重，再看「核心路由模型池 OpenRouter 报价变动摘要」。

### Step 3：补充检索与一跳官方核实
1. 对 `prefetch_digest.md`「覆盖不全 / 重点追踪需搜索兜底清单」列出的**需主动检索补位项**（含 `search_only` 重点观察产品如 Superconductor、Perplexity Teammates、Lindy、Factory、飞书/钉钉企业 Agent，以及限流、空壳、仅月份精度或无日期网页源），逐项执行对应 `fallback_query`（结合条目附带的 `focus_note` 关注重点核查）。
2. 逐组执行「开放搜索词（含早期黑马首发雷达 `dark_horse_launches`）」，补齐白名单之外刚露头的多人云工作区、团队协作与安全合规动态。
3. **一跳核实原则（区分发帖/修订时间与真实首发里程碑）**：
   - 聚合与社区线索（AI HOT、HN、Show HN、X/Twitter、媒体转述）的时间戳只是**发帖/提交/收录时刻**，GitHub `repo_pushed`、Atom `atom_updated`、HuggingFace `model_modified` 等亦可能因修文档刷新——**绝不等于产品或功能在窗口内首发**。
   - 凡来自聚合流、厂商 DevRel/员工科普或倒数日连载（如 `Advent of ...`、教程/技巧帖、`tip` 类条目）以及二次转述大号的线索，入正稿前必须追一跳一手来源（官网公告、Changelog、GitHub Release、论文页或厂商官方首发帖），核实**拟写具体变化的真实发生日期**（首次上线日期或窗口内新的版本/GA/扩区/定价/实证里程碑）。
   - 若功能首发早于锁定窗口且窗口内无实质新变化，**直接剔除**（亦不降级塞入 `infra_practice` 或 `watchlist`）；严禁把社媒发帖时刻拼接到无日期帮助文档上冒充窗口内首发。
   - 核实到一手来源后，正稿 `source_url` 与 `published_at` 须改填一手链接与一手真实时间（厂商官方账号确为唯一首发源时除外）；仍处于 `infra_practice`（14 天）或 `interviews`（21 天）窗口内的近期论文/工程文/访谈，按其真实发表日期归档，不写成当日首发。同产品同日连发小补丁（如 `v0.16.6` 与 `v0.16.7`）合并为一张卡片综合解读。

### Step 4：编辑筛选与撰写 `cache/{date}/report.json`
对照 `sources/profile.yaml` 的主次轴与双决策视角做编辑判断，严格遵守 `schemas/daily_v2.schema.json`（`version: "2.0"`）：

1. **硬约束（脚本强制校验）**：
   - `models.items`、`agents.tracks.*`、`signals_takeaways.policy_security` 的 `published_at` 必须落在锁定窗口内；仅日期且压在窗口边界的条目若查不到精确时刻，放入 `watchlist`，禁止补造午夜 `00:00:00`。
   - 所有 `source_url` / `ref_url` 必须为真实可点 `http(s)://` 链接；报告内 `dedup_key` 唯一。
   - `models.market_deltas` 中 `kind="delta"` 必须精确对应 `hard_data_delta.json` 中 `status="changed"` 的记录；无基线或口径刚切换（`basis_changed`）只能写 `kind="snapshot"`，严禁无基线写“上升/下降”。
   - `infra_practice` 可放宽至 14 天内新近工程文章或高价值项目；`interviews` 可放宽至 21 天内首次发现的重要访谈。

2. **版面顺序与选编纪律（Agent 优先、中美主干、增量去重、不凑数）**：
   - **跨日增量去重与高频收敛**：写稿前对照 `prefetch_digest.md`「近期已报道索引」，演练时审阅 `finalize-daily --dry-run` 输出的 `advisory_warnings`；同一事件被二手媒体或大号换链延后转述直接跳过，首页 `highlights`、`actions` 与 `watchlist` 亦不得把旧闻或已淘汰回顾重新带回正稿。若确有跨日实质新进展（如 Preview→GA、监管升级、新独立基准），正文首句点明相对前次报道的增量变化。全赛道高频发版项目的常规小补丁与日常 beta 修补按 `sources/profile.yaml` 的 `exclude_noise` 收敛，不逐日刷屏。
   - **今日要点（`highlights`，3–5 条，平淡日 1–2 条）**：定位为**锁定窗口内的增量事实速览**（跨产品宏观趋势归纳留给周报 `weekly_themes`）。日常默认优先放**云端、团队协作与个人 Agent** 的重要变化及全司 Token 路由/合规大事；仅当中美一线实验室发布换代旗舰模型（如 GPT / Claude / Gemini / DeepSeek / Qwen 代际更新）时由模型居首。严格坚持**一事一条**（仅同一事件的关联更新、且单个来源即可支撑整条要点时可合并）：`point` 用短句直写“谁 + 做了什么具体动作或关键数字”（建议 15–32 字、不含冒号），`detail` 用 1 句补齐核心机制、关键约束或直接可用点（不复读 `point`），`ref_url` 与该条事件一一对应。**禁止强行把多家无关更新拼成一条再套“从 A 转向 B / 进入深水区 / 形成共识 / 全面演进”等趋势高帽。**
   - **卡片 `takeaway` 可选且反过度拔高**：`agents`、`models` 与 `infra_practice` 的 `takeaway`（启示/判断/启发）均为**可选字段**，宁缺毋滥。仅当该条目对选型、成本、权限/安全设计或产品交互有明确落点时写 1 句具体参考；纯事实播报、常规迭代或单次基准刷榜直接省略，不把单家产品的一次功能更新拔高为“全行业转向 / 彻底切换 / 成为标配 / 教科书范式”。
   - **一、Agent 产品演进（`agents.tracks`，首屏第一大节）**：
     - `team_cloud`（团队协作与云端 Agent，头号重点）：多人同会话/共享云盘、后台常驻定时与事件任务、多底层 Agent 控制面（如 Omnigent / Superconductor / Warp Oz）、审批阻塞与接管、跨部门业务流协同（如 Gumloop / Lindy）、权限隔离与席位/积分拆账；
     - `super_agent`（Super Agent · 云工作台）：跨浏览器/文件/代码的多沙箱扇出、长任务预算控制、检查点恢复与验收；
     - `personal_agent`（Personal Agent · 个人助手）：跨端同步、移动端审批桥、混合账号池接替与协办收件箱（如 Cindy / Hermes）；
     - `coding_agent`（编程与研发 Agent，**高门槛收敛**）：**砍掉本地 CLI / IDE 常规小版本与例行增删模型 ID**，仅保留向 PR 自动审查放行、云端后台委托、自适应 CI 降本或客户端无头自检延伸的重要变化；
     - 在摘要中自然点明产品身位（大厂生态 / 标杆创业公司 / 初创黑马），遇到单点自报增长倍数时指出缺基线边界，不直接外推留存定论。
   - **二、模型与算力定价（`models`）**：
     - 聚焦**美国（OpenAI / Anthropic / Google / xAI）与中国（DeepSeek / Qwen / Kimi / GLM / 豆包 Seed / 混元 / MiniMax）**前沿实验室主干进展；主力模型且有完整对比数据时设 `tier="major"` 附 `benchmarks` 表，其余用 `tier="brief"`。
     - **严控非中美区域模型（`region="Other"`）**：常规地方语种或训练计划一律不入正卡；仅当出现新架构范式且显著改变路由成本（如零输出 Token 决策模型）或登顶全球主流榜单时例外收录。
     - **报价解读去伪存真**：区分闭源官方调价与开源权重在 OpenRouter 上的第三方聚合商地板价波动，未核实厂商官方 API 降价前不得将聚合挂单跳变定性为官方降价。
   - **三、Agent 底座、记忆与工程实践（`infra_practice`）**：聚焦可迁移到云 Agent 平台的沙箱隔离（如 E2B / Daytona）、团队与个人记忆、MCP/A2A 协议、防破坏快照与在线等价性验证（30 天内正式归档已录仓库仅在重大新版本时保留）。
   - **四、风险合规、观点与可试启示（`signals_takeaways`）**：高危安全/供应链/数据主权风险、一线负责人实战访谈，以及 **0–2 条**高含金量行动启示（平淡日留空 `[]`，禁止凑满 4 条或复读前文），在标题或正文中明确区分 **【对内提效与网关治理】** 与 **【对外云/协作产品借鉴】**。
   - **空板块与 `watchlist`**：空板块和空赛道保留 `[]` 由渲染器自动隐藏；高关注但暂缺一手实锤的线索放进 `watchlist`（0–4 条）。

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

## 周报工作流（4 步，15 分钟产品战略与提效内参）

1. **初始化周报窗口**：
   ```bash
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py init-weekly --end-date {YYYY-MM-DD} --now {ISO8601}
   ```
   读入 `cache/weekly/{end_date}/manifest.json` 列出的 7 日正式归档素材（优先 `reports/daily/*.json`，缺 JSON 时降级参考正式 `.md` 或钉钉归档 `.md`，不读未归档缓存草稿；首屏头部会自动展示纳入日与缺失日）。若存在缺失日，用定向周级检索补查重点模型、协作/云 Agent 与初创黑马发布并完成一跳核实。
2. **战略综合与重点产品深拆（严禁写成 7 日流水账缩印版）**：
   - 从一周素材中提炼 **8–12 个真正影响内部提效落地、网关路由选型或对外云 Agent 产品设计的关键变化**（稀薄周允许少于 8 条），对拟升级进 `weekly_themes`、`agent_tracks`、`deep_reads` 或 `risks` 的条目复核其原始发布里程碑与一手来源（不仅限于社媒链接，也包括引用无日期帮助页的日报条目），剔除旧功能回顾或跨日重复包装，撰写 `cache/weekly/{end_date}/report.json`（遵循 `schemas/weekly_v2.schema.json`）：
     - `weekly_themes`（1–3 条）：围绕具体决策命题归纳跨产品共性趋势；
     - `agent_tracks`（排在模型之前的主舞台）：`headline_trend` 按核心产品机制横向对比（如后台常驻触发、共享产物、阻塞审批、多底层控制面），而非逐家罗列；
     - `deep_reads`（1–3 篇，对应「本周产品深拆与工程借鉴」）：**优先挑选 1–2 家本周高信号或重点跟踪的云/协作/黑马产品（如 Superconductor、Omnigent、Kortix、Dust、Warp Oz、Gumloop、Cindy 等）做产品机制深拆**，在 `summary` 与 `engineering_takeaway` 中讲清四点：① 切入场景与协作工作流；② 云沙箱/多智能体/接管运行机制；③ 商业化计费与毛利控制；④ 对公司内部提效与外部产品化的直接借鉴（重大工程复盘可并列入选）；
     - `models_update`：按中美主力梯队与真实任务成本归纳路由坐标更新，剔除单日聚合挂单毛刺；
     - `next_week_focus`：
       - `risks`：**严格执行“一事一卡”**（每张卡片仅陈述单一已核实来源支撑的风险事件，严禁把多起无关事件拼进单链接卡片，严禁把日报 `watchlist` 未核实传言直接升格为既定风险）；
       - `next_actions`（1–4 条）：明确按 **【对内提效试点】** 与 **【对外产品假设验证】** 给出可低成本验证的具体动作（无把握时允许少写或留空）。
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
1. **日期 / 周期** 与今日要点 / 本周核心趋势主线（`highlights` / `weekly_themes`）；
2. 各非空板块的关键条目标题与结论（Agent 优先，空板块不列）；
3. 产物路径（可点击 `.html` 与 `.md` 绝对路径）、邮件投递结果与钉钉文档链接（如触发）。
