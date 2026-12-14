# 验证记录（VERIFICATION）

本文档记录「骑手招聘 Agent 化信息收集平台 · 任务 4/5：管理驾驶舱与配置后台」的可复现自动化验证命令、输入与期望输出。

## 1. 一条命令全量验证

```bash
bash scripts/verify.sh
```

> 若在自定义虚拟环境运行，可传入 `PYTHON_BIN=<python> PYTEST_BIN=<pytest> RUFF_BIN=<ruff> bash scripts/verify.sh`。

## 2. 分项验证命令、输入与期望输出

### 2.1 代码规范与自动化单测（AC1–AC7）

- **命令**：
  ```bash
  ruff check app tests scripts
  pytest -v --cov=app --cov-report=term-missing
  ```
- **输入**：`tests/test_cockpit_contract.py`（内置 12,000 条确定性合成事件与 5 域基线配置）
- **期望输出**：
  - `ruff check` 输出 `All checks passed!`
  - `pytest` 9/9 用例全部 `PASSED`（覆盖率 ≥91%）：
    1. `test_ac1_twelve_thousand_events_exact_sql_reconciliation_all_7_kpis`：12,000 条事件在全量与 5 组多维筛选下，7 项核心 KPI（含均值与 P95）与独立 SQL 完全一致；
    2. `test_ac2_zero_pii_response_scanner_across_all_cockpit_filters`：扫描器反例自检 + 14 组筛选参数响应体零 PII 断言；
    3. `test_ac3_all_five_panels_filter_by_channel_city_station_and_date`：漏斗、渠道、站点缺口、并发曲线、AI 质检五块四维联动筛选；
    4. `test_ac4_and_ac5_dual_approval_diff_rollback_and_task1_llm_visibility_contract`：草稿提交、同人审批 `403 SAME_PERSON_APPROVAL_FORBIDDEN`、第二人复核发布、版本 Diff、任务 1 契约 `FORBID_SEND_TO_LLM`、Outbox HMAC-SHA256 验真、一键回滚；
    5. `test_ac6_watermarked_csv_and_xlsx_export_and_audit_log`：带水印 CSV 与 OOXML `.xlsx`（单元格 + `<headerFooter>` + 审计表）及 `export_audit_logs` SHA-256 核对；
    6. `test_staff_jwt_auth_scopes_prod_isolation_and_strict_postgres`：HS256 JWT 验签/过期/Scope 隔离、生产禁演示令牌与默认密钥、PostgreSQL 严格模式防静默降级；
    7. `test_vault_mock_and_spdx_license_checker`：共用契约 Vault Mock 与 SPDX 许可检查器单测；
    8. `test_ac4_stale_draft_rejected_with_409_without_mutating_version_or_outbox`：双草稿并发修改同一基线时，后审旧草稿返回 `409 STALE_BASE_VERSION` 且版本与 Outbox 均不变；无正文 `rebase` 自动三方合并保留双方无冲突改动至最终发布，同字段冲突返回 `409 REBASE_CONFLICT`；
    9. `test_auth_me_and_production_jwt_login_flow`：验证 `/api/v1/auth/me` 与 `APP_ENV=production` 下禁用 `dev-token` 后使用签名 HS256 Bearer JWT 正常认证并读取驾驶舱数据。

### 2.2 12,000 条合成事件生成与独立 SQL 核对（AC1）

- **命令**：
  ```bash
  DATABASE_URL="sqlite:///./cockpit_verify.db" python3 scripts/generate_events.py --count 12000
  DATABASE_URL="sqlite:///./cockpit_verify.db" python3 scripts/reconcile_sql.py --database-url "sqlite:///./cockpit_verify.db"
  ```
- **期望输出**：
  - `events_inserted: 12000`（`candidates_generated: 2977`）
  - `status: "RECONCILED_EXACT_MATCH"`，全量、城市、渠道、站点+日期 4 组场景 15/15 指标全部精确相等。

### 2.3 生产依赖许可审计（Python + NPM，零 GPL / AGPL / LGPL / MPL）

- **命令**：
  ```bash
  python3 scripts/check_licenses.py --prod-from pyproject.toml --npm-lock web/package-lock.json --min-count 10
  ```
- **期望输出**：Python 与 NPM 生产依赖全部通过，`violations=0`。

### 2.4 Docker Compose（PostgreSQL 16 + Valkey + FastAPI + React/AntD）全栈端到端验证

- **命令**：
  ```bash
  docker compose up -d --build
  curl -sf http://127.0.0.1:8000/healthz
  docker compose exec -T cockpit-api python scripts/check_licenses.py --all-installed --min-count 10
  docker compose exec -T cockpit-api python scripts/reconcile_sql.py \
    --database-url "postgresql+pg8000://rider:rider_demo_pass@postgres:5432/rider_cockpit" \
    --api-base-url "http://127.0.0.1:8000"
  bash scripts/curl_smoke.sh
  docker compose down -v
  ```
- **期望输出**：
  - `/healthz` 返回 `postgres_enabled: true`, `redis_enabled: true`, `total_events: 12000`；
  - `http://127.0.0.1:8080/` 返回构建后的 React + Ant Design 5 管理驾驶舱；
  - 实时 PostgreSQL 16 原生 SQL 核对输出 `RECONCILED_EXACT_MATCH`；
  - `scripts/curl_smoke.sh` 输出 `ALL LIVE CURL SMOKE CHECKS PASSED!`。
