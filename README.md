# 骑手招聘 Agent 化信息收集平台 · 任务 4/5：管理驾驶舱与配置后台

本仓库为「骑手招聘 Agent 化信息收集平台」**任务 4/5：管理驾驶舱与配置后台**的完整可运行交付成果，严格遵循**共用接口契约 v1**，采用 `Python 3.12 + FastAPI`、`PostgreSQL 16 (pgvector)`、`Valkey 7.2` 与 `React 18 + Ant Design 5`（Nginx 反向代理），支持 `docker compose up` 一键启动、12,000+ 条合成事件生成与独立 SQL 核对、聚合接口零个人信息扫描、五模块四维度筛选、双人复核发布/差异对比/一键回滚、任务 1 `llm_visible=false` 契约导出与带水印 CSV/Excel 审计导出。

> 合规声明：全部事件、站点、政策与员工账号均为 100% 合成数据，不含任何真实个人信息，不调用任何境外大模型。全部 Python 与前端生产依赖仅使用 MIT / Apache-2.0 / BSD / ISC / PSF 许可（零 GPL / AGPL / LGPL / MPL）。

## 目录结构

```text
.
├── docker-compose.yml              # 一键启动 postgres(pgvector:pg16) + valkey(7.2) + cockpit-api(:8000) + cockpit-web(:8080)
├── Dockerfile                      # Python 3.12-slim 后端生产镜像
├── pyproject.toml                  # 零 GPL/AGPL/LGPL/MPL 生产依赖声明
├── app/
│   ├── main.py                     # FastAPI /api/v1/* REST 接口 + {code, message} 错误体 + 契约 Mock
│   ├── auth.py                     # 标准库 HS256 员工 JWT 鉴权与按接口 Scope 校验（生产禁用演示令牌）
│   ├── db.py                       # SQLAlchemy 2 表结构与 PostgreSQL 严格模式（REQUIRE_POSTGRES=true 禁静默降级）
│   ├── seed_data.py                # >=12,000 条零 PII 确定性合成事件生成器 + 5 域基线配置
│   ├── metrics.py                  # SQL 聚合引擎（7 核心 KPI + 5 模块 + 4 维筛选）+ 响应体零 PII 扫描护栏
│   ├── config_service.py           # 草稿→第二人复核→发布、结构化 Diff、一键回滚、任务 1 契约导出与 HMAC Outbox
│   ├── exporter.py                 # 带水印 CSV（UTF-8 BOM）与标准 OOXML .xlsx 导出 + 导出审计留痕
│   └── schemas.py                  # 共用接口契约 v1 与配置/驾驶舱完整模型
├── web/                            # PC 端管理界面（React 18 + Ant Design 5 + Vite + TypeScript）
├── scripts/
│   ├── generate_events.py          # 合成事件生成脚本（默认 12,000 条，>=10,000）
│   ├── reconcile_sql.py            # 独立原生 SQL 核对脚本（验证全部 7 项核心 KPI 与接口完全一致）
│   ├── curl_smoke.sh               # 线上容器端到端 curl 冒烟测试
│   ├── check_licenses.py           # Python + NPM 生产依赖严格 SPDX 许可审计
│   ├── export_openapi.py           # 导出 docs/openapi.json
│   └── verify.sh                   # 一条命令运行全部校验（ruff + pytest + 12k SQL 核对 + 许可 + OpenAPI + Web 构建）
├── tests/test_cockpit_contract.py  # AC1–AC7 契约、零 PII 扫描、双人复核、水印导出、JWT 与严格数据库单测
└── docs/
    ├── openapi.json                # OpenAPI 3.1 完整接口规范
    └── VERIFICATION.md             # 可复现验证记录（命令、输入、期望输出）
```

## 一键启动（Docker Compose）

```bash
docker compose up -d --build
```

- PC 端管理驾驶舱与配置后台：`http://127.0.0.1:8080`
- 后端交互式 OpenAPI 文档：`http://127.0.0.1:8000/docs`
- 健康检查（验证 PostgreSQL + Valkey + ≥12,000 事件）：`curl -sf http://127.0.0.1:8000/healthz`

停止并清理：
```bash
docker compose down -v
```

## 一条命令运行全部自动化测试与 SQL 核对

```bash
bash scripts/verify.sh
```

## 安全与生产配置说明

- **员工接口鉴权（`app/auth.py` & `GET /api/v1/auth/me`）**：全部驾驶舱、导出与配置接口强制校验签名合法、未过期的 **HS256 Staff JWT** 与按接口 Scope（`cockpit:read` / `cockpit:export` / `config:read` / `config:write` / `config:approve` / `config:rollback` / `events:read` / `vault:detokenize`）；`APP_ENV=production` 下硬拒绝演示前缀令牌、默认密钥与 `/api/v1/auth/dev-token`，PC 前端自动切换至「员工 Bearer JWT 登录」弹窗并通过 `/api/v1/auth/me` 校验身份。
- **并发发布保护与三方合并变基（`app/config_service.py`）**：发布与回滚在事务开始即通过 PostgreSQL 事务级咨询锁 `pg_advisory_xact_lock` + 固定单例锁行 `config_publish_lock(id=1) FOR UPDATE` 跨进程串行化，再读取最新版本并校验 `base_version == latest_version_no`；基线落后直接返回 `409 STALE_BASE_VERSION`（版本与 Outbox 均不变）。前端「变基重算」（`POST /api/v1/config/drafts/{id}/rebase` 无正文）自动执行字段级三方合并（`base` / `latest` / `draft`），保留最新版上的无冲突改动；同字段冲突返回 `409 REBASE_CONFLICT` 提示人工处理。CI 在真实 PostgreSQL 16 上通过 `scripts/test_pg_concurrency.py` 验证双进程并发审批一成一报 `409`、Outbox 仅增 1 条。
- **数据库降级策略（`app/db.py`）**：`docker-compose.yml` 与生产环境默认 `REQUIRE_POSTGRES=true`，PostgreSQL 初始化失败直接抛 `RuntimeError` 禁止静默降级；仅本地无库单元测试在输出明确 `WARNING` 后允许回退本地 SQLite。
- **任务 1 通知边界**：配置发布与回滚均生成带 HMAC-SHA256 签名的 `config.published` / `config.rolled_back` Outbox 事件（`GET /api/v1/events/outbox`）及最新契约快照（`GET /api/v1/config/task1-export`），供任务 1 在集成联调时消费生效。

## 验收标准（AC0–AC7）逐条对应

| 验收项 | 实现与验证证据 |
| --- | --- |
| **AC0 可运行成果** | 公开源码仓库 + `docker-compose.yml`（PG16 + Valkey + FastAPI + React/AntD）一键启动 + GitHub Actions 三 Job 全绿 CI |
| **AC1 ≥1 万条事件与 SQL 核对一致** | `scripts/generate_events.py` 生成 **12,000 条**合成事件；`scripts/reconcile_sql.py` 独立执行原生 SQL（含 ANSI 窗口函数精确 P95）在全量及城市/渠道/站点+日期筛选下与 API **15/15 字段完全一致**（CI 在真实 PostgreSQL 16 实时复跑通过） |
| **AC2 聚合接口零 PII** | `app/metrics.py` 仅输出聚合字段并内置 `scan_payload_for_pii` 响应体守卫；`test_ac2_*` 扫描 14 组筛选组合响应体，确认 0 个人信息键、0 原始/掩码手机号/身份证/银行卡 |
| **AC3 五大模块四维筛选** | 漏斗、渠道效果、站点名额缺口、会话并发曲线（含设计容量线）、AI 质检摘要均支持按 `channel` / `city` / `station_id` / `date_from..date_to` 实时联动筛选 |
| **AC4 双人复核、差异与一键回滚** | `test_ac4_and_ac5_*` 与 `test_ac4_stale_draft_*` 验证草稿→提交→第二人复核发布（同人审批返回 `403 SAME_PERSON_APPROVAL_FORBIDDEN`、过期基线返回 `409 STALE_BASE_VERSION` 不改版本与 Outbox，支持 `rebase` 重算差异）、`/api/v1/config/diff` 差异对比、`/api/v1/config/versions/{v}/rollback` 一键回滚及 HMAC-SHA256 签名 Outbox 事件 |
| **AC5 大模型不可见字段契约** | `GET /api/v1/config/task1-export` 与签名 Outbox 事件中，所有 `llm_visible=false` 字段显式标记 `send_to_llm: false`、`llm_policy: "FORBID_SEND_TO_LLM"` 并列入 `forbidden_llm_fields` |
| **AC6 带水印 CSV/Excel 导出与留痕** | `POST /api/v1/cockpit/export` 支持 UTF-8 BOM CSV 与标准 OOXML `.xlsx`（含单元格水印横幅、页眉页脚水印及 `Watermark_Audit` 工作表），同步写入 `export_audit_logs`（含 SHA-256 与水印原文） |
| **AC7 一条命令全绿与验证记录** | `bash scripts/verify.sh` 全绿（`ruff` 0 违规、`pytest` 9/9 通过、覆盖率 ≥91%、12k SQL 核对一致、Python+NPM 生产依赖 0 许可违规、OpenAPI 同步、React+AntD 构建成功），详见 [`docs/VERIFICATION.md`](docs/VERIFICATION.md) |
