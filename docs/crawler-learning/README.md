# Fund Intelligence Lab：学习与运行入口

本项目已从“基金看板里的若干网络请求”渐进拆成公开基金数据的 Web Intelligence / AI 数据采集实验平台，同时保留基金估值这一真实应用场景。

核心链路是：

```text
Source Registry -> Scheduler -> Redis/Celery -> HTTP/Browser Worker
  -> Raw Artifact -> Parser -> Normalizer -> Quality Gate
  -> Versioned Dataset / API
```

本机 Docker Compose 是目标完整运行环境；GitHub Pages 只读取提交到 `frontend/public/data/` 的脱敏版本化快照，不访问 crawler 写接口、artifact store、数据库或个人持仓。

## 从这里开始

1. 阅读 [架构与边界](architecture.md)，理解 artifact、observation、record 为什么分开。
2. 按 [五个实验](labs/) 依次复现 HTTP、幂等、Playwright、质量版本和受限修复。
3. 新接来源前先执行 [数据源政策](source-policy.md)，再更新带日期的来源复核记录。
4. 用 [验收矩阵](acceptance.md) 区分实现、离线验证、真实来源、真实依赖和部署证据。
5. 用 [JD 证据矩阵](jd-evidence-matrix.md) 把实验产物映射到 Shopee AI 数据工程岗位要求。

## 当前阶段（2026-09-21）

| 阶段 | 已实现 | 当前证据边界 |
| --- | --- | --- |
| P0 | crawler v0 基线、ADR、学习实验、来源政策、fixture/回放合同、005918/003095 canary | 真实 canary 已通过合同；不固定估值数值 |
| P1 | SQLAlchemy/PostgreSQL 模型、Alembic、Celery/Redis、scheduler、lease 接管、幂等、域名限速、重试/重放、SQLite 只读迁移 | 离线测试与 Alembic/Compose 配置通过；真实 Compose/PostgreSQL/Redis/Celery 因本机 Docker 服务权限未运行 |
| P2 | Playwright worker、动态实验站、artifact store、质量门、NDJSON/Parquet、可选 OTel/Prometheus/Grafana | 本机 Chromium 动态/懒加载/iframe 验收通过；不是公开站点浏览器证据 |
| P3 | incident、repair evidence pack、只读工具接口、`codex/repair/` 分支及 Git 写入范围门禁 | 门禁和离线修复测试已实现；完整“破坏解析器—候选补丁—真实 canary”演练仍未运行，禁止自动合并/发布 |

## 常用入口

```powershell
cd backend
python -m pytest -q
alembic -c alembic.ini upgrade head
alembic -c alembic.ini check

$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
python scripts/check_sources.py --live --codes 005918 003095 --output-dir .harness/canary
python scripts/check_dynamic_lab.py --url http://127.0.0.1:8088/ --output-dir .harness/dynamic-lab
python scripts/run_crawler_load.py --count 500
```

`check_sources.py` 只在显式 `--live` 时联网；原始响应保存在被 Git 忽略的 `.harness/`。Windows 终端需显式启用 UTF-8，否则中文来源字段可能在输出证据前触发编码错误。

术语约定：artifact 是不可变原始内容；observation 是一次响应的状态与时间；normalized record 是带 parser/schema 版本的业务事实；回放只读取已有 artifact，绝不重新访问来源。
