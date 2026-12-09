# AI Report (v2.0)

面向负责公司 AI 提效落地、Token 网关治理与对外产品规划的技术与产品负责人的 AI 行业晨报与周报 Skill。首要聚焦 **云端、团队协作与个人 Agent 产品及工程底座演进**（涵盖大厂生态、标杆独角兽与初创黑马；本地 Coding CLI 高门槛收敛），稳态跟踪 **中美前沿模型能力与全司 Token 路由性价比**。

每次生成同步校验并输出结构化 `.json` 内容真源，以及原生渲染的 `.html`（移动端优先邮件正文）和 `.md`（电脑/Antigravity 阅读与钉钉同步直传源）。

## 快速开始

1. 配置 `.env`（仅正式发信时需要）：

   ```bash
   cp .env.example .env
   ```

2. 安装 Python 依赖（仓库根目录 `.venv`）：

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r skills/ai-daily-report/requirements.txt
   ```

3. 常用脚本入口（从仓库根目录执行）：

   ```bash
   # 日报初始化、批量预抓取（已归档日期强抓对比可加 --force）、校验与双格式交付
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py init-daily --date YYYY-MM-DD --now ISO8601
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py prefetch-daily --date YYYY-MM-DD
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date YYYY-MM-DD --dry-run
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date YYYY-MM-DD --no-email
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-daily --date YYYY-MM-DD --env .env

   # 周报初始化、校验与双格式交付
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py init-weekly --end-date YYYY-MM-DD --now ISO8601
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-weekly --end-date YYYY-MM-DD --dry-run
   .venv/bin/python skills/ai-daily-report/scripts/report_runner.py finalize-weekly --end-date YYYY-MM-DD --env .env
   ```

## 目录结构

- `.agents/skills/ai-daily-report`：仓库级 Skill 软链接入口（指向 `skills/ai-daily-report`）
- `skills/ai-daily-report/SKILL.md`：v2.0 日报与周报核心编辑工作流
- `skills/ai-daily-report/sources/profile.yaml`：双主轴读者画像与降噪边界
- `skills/ai-daily-report/sources/whitelist.yaml`：按赛道整理的机器预抓源与 4 组开放查询
- `skills/ai-daily-report/schemas/`：`daily_v2.schema.json` 与 `weekly_v2.schema.json`
- `skills/ai-daily-report/scripts/`：窗口锁定、并发预抓取、硬数据 delta、结构校验、双格式渲染、归档、SMTP 幂等发信与钉钉回读校验
- `skills/ai-daily-report/templates/`：`daily.{html,md}.j2` 与 `weekly.{html,md}.j2`
- `skills/ai-daily-report/workflows/`：`dingtalk-daily.md`（每日授权晨报）与 `dingtalk-weekly.md`（每周授权周报）同步钉钉 `AI晨报/YYYY-MM/` 规范
- `reports/{daily,weekly}/`：持久化归档产物（`.json`、`.html`、`.md`；其中 `reports/daily/*.json` 同步作为跨日去重与 30 日仓库冷却的唯一真相源）
- `cache/`：当日预抓快照与 14 天滚动缓存；`cache/delivery_state/` 与历史 `hard_data_snapshot.json` 持久保留，不随普通缓存清理删除
