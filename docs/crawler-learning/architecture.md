# 架构、数据流与边界

## 已落地的数据流

```text
SourceDefinition registry
  -> Celery beat / API job
  -> Redis broker -> http 或 browser queue
  -> domain token-bucket + bounded retry
  -> RawArtifact（按 SHA-256 写本地 store）
  -> ArtifactObservation（状态、响应摘要、抓取时间）
  -> parser + target binding -> NormalizedRecord
  -> QualityReport -> PostgreSQL
  -> replay / NDJSON / Parquet / read-only tools / public snapshot
```

主要实现位于 `backend/app/crawler/`：

| 模块 | 责任 |
| --- | --- |
| `contracts.py`、`registry.py` | 来源白名单、URL 模板、模式、限速、保留期、版本与质量规则 |
| `adapters.py`、`browser.py` | HTTP/Playwright 抓取及纯解析、目标身份绑定 |
| `artifacts.py`、`repository.py` | 内容寻址 artifact 与 PostgreSQL/SQLite 元数据 |
| `pipeline.py`、`quality.py` | 抓取、解析、标准化、版本化记录和质量决策 |
| `celery_app.py`、`tasks.py`、`rate_limit.py`、`retry.py` | 队列、lease 接管、跨 worker 限速、分类重试与终态失败 |
| `repair.py`、`readonly_tools.py` | incident/evidence pack 与本地只读 Agent 接口 |
| `export.py` | 可追溯 NDJSON/Parquet 数据集 |

现有 `/api/v1/funds`、估值、持仓和 WebSocket 合同保持兼容；新增字段只表达 `method`、`input_run_ids`、`as_of`、`coverage_pct` 与 `quality_flags`，不产生未经校准的置信度分数。

## 运行拓扑

`compose.yaml` 定义 PostgreSQL、Redis、Alembic migration、API、HTTP worker 和 scheduler。浏览器 worker/dynamic-lab 位于 `browser` profile；OTel collector、Prometheus、Grafana 位于 `observability` profile。对外端口均只绑定 `127.0.0.1`。

代码、迁移、Compose config 与离线队列语义已经验证，但当前机器无法启动 Docker Desktop 服务，所以尚无真实容器内 PostgreSQL/Redis/Celery 多进程证据。这一缺口不能由 SQLite、eager Celery 或 `docker compose config` 替代。

## HTTP 与浏览器边界

HTTP 是默认路径。只有 `SourceDefinition.mode=browser`、目标在本地/批准白名单内，且 HTTP 无法得到目标数据时才进入 Playwright 队列。浏览器 adapter 不处理登录、验证码、付费墙或反自动化绕过。

本机 dynamic-lab 已验证 JavaScript 渲染、延迟内容和 iframe 捕获；该实验只说明 Playwright 执行和 provenance 链有效，不说明任意公开网站可被采集。

## 真实 canary

2026-09-21 的 v6-final 低频 canary 保存于本机忽略目录 `backend/.harness/canary-live-20260921-v6-final/`。报告 `report-c7a53886f7bb434ba96b6740d7eae002.json` 的 SHA-256 为 `F20B68DFDFDDB82CE562E91664F73AC7C0D82868FEBC8F81F08745B04A7FD45E`：

- `fundgz.1234567.com.cn/js/{code}.js` 对两个代码都返回相同“页面未找到”HTML，HTTP 200 但解析失败；失败响应仍作为 artifact 保存。
- 005918：v2 NAV/跟踪/持仓 parser 均从不可变原文验证基金代码；已公布 NAV 恰为行情日前一交易日，跟踪标的“沪深300指数”和腾讯当日 full quote 均通过质量门，形成 `tracking_index_proxy`。它是模型估值，不是官方净值；`coverage_pct=100` 只表示指数代理暴露口径，不表示真实持仓覆盖。
- 003095：v2 NAV/跟踪/持仓目标身份验证通过；持仓响应还同时匹配请求年份及非空记录的披露季度年份。已公布 NAV 和持仓披露通过，来源未披露跟踪指数。由于 crawler 尚未迁入逐股票行情，持仓模型明确为 `not_run`，canary 以 documented degraded 通过。

canary 合同验证来源身份、时间、新鲜度、artifact、parser/schema 版本、字段 provenance、质量决策和降级原因，不固定任何净值、估值、行情或持仓数值。

## 数据与发布边界

普通 artifact 默认保留 30 天，故障证据 90 天；Git fixture 必须最小化、脱敏并说明来源。GitHub Pages 只构建 `fund-intelligence.snapshot.json`，不会发布 artifact、SQLite、原始持仓或写接口。Agent 只可在 `codex/repair/` 隔离分支修改 adapter、parser 和相应测试；DB migration、权限、公共 schema 与部署配置必须人工处理，合并和发布必须人工批准。
