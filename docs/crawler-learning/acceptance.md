# 验收标准与当前证据

任何阶段都必须区分“实现存在”“离线验证”“真实来源”“真实依赖”和“已部署”。mock、fixture、SQLite、Compose 配置、绿色 CI 或浏览器模拟只能证明其本身。

## 2026-09-21 验收快照

| 级别 | 验收对象 | 当前结论 | 证据与边界 |
| --- | --- | --- | --- |
| E0 单元 | URL、解析、标准化、质量、错误分类 | 通过 | 后端全量 `920 passed`；前端 `168 passed`；扩展 `36 passed` |
| E1 契约 | adapter—parser—provenance | 通过（离线） | 冻结正反 fixture、目标身份绑定、parser/schema 版本 |
| E2 回放 | 同 artifact 确定性与版本并存 | 通过（离线） | artifact hash + parser/schema version + output hash |
| E3 集成 | 队列、lease、重试、幂等、迁移 | 部分通过 / 真实依赖阻塞 | SQLite/eager/故障用例与 Alembic 通过；真实 PostgreSQL/Redis/Celery 多进程因 Docker 服务权限未运行 |
| E4 浏览器 | JS、懒加载、iframe、DOM 变化/退出 | 通过（本地实验站） | `backend/.harness/dynamic-lab-live/report.json`：Chromium、4 records、accepted；不是公开站点证据 |
| E5 500 任务负载 | 无丢失、无重复、吞吐/延迟 | 通过（合成 localhost/SQLite） | 500 succeeded，0 failed/queued；p50 1.847s、p95 5.895s、2.913 tasks/s；不是互联网或多进程规模 |
| E6 真实源 canary | 005918 正常链、003095 可解释降级 | 通过（2026-09-21 v6-final） | `report-c7a53886f7bb434ba96b6740d7eae002.json`；NAV/tracking/holdings 使用目标身份绑定的 v2 parser，holdings 同时绑定请求年份和披露季度，005918 normal，003095 degraded，证据完整 |
| E7 故障注入 | 429/5xx/坏 HTML/毒任务/浏览器退出/依赖中断 | 部分通过（离线） | 来源与 worker 故障 fixture 已覆盖；真实 broker/DB 短暂不可用恢复待 Compose |
| E8 Agent 修复 | 破坏 parser 后隔离修复、回放、canary | 未运行 | evidence pack、只读工具与 Git 范围门禁已实现，但不等于完整自修复演练 |

## Canary 合同

每个代码的证据包必须包含：

- 经过批准的 `source_id`、域名、规范化 URL 和来源复核版本；
- 抓取开始/结束时间、响应状态/类型、artifact SHA-256、parser/schema/registry 版本；
- 业务时间、新鲜度、字段 provenance、质量门结果和可判定的降级原因；
- 模型的 `method`、`input_run_ids`、`as_of`、`coverage_pct` 口径与 `quality_flags`；
- 失败输入仍保留 observation/artifact，不以 fallback 覆盖失败事实。

禁止固定实时业务数值。005918 的通过政策是 normal estimate；003095 允许 documented fallback。两者的 Pages 快照均只发布已公布净值，不把 canary 模型值静态冒充实时估值。

## 可复现命令

```powershell
cd backend
$env:PYTHONUTF8='1'
$env:PYTHONIOENCODING='utf-8'
python scripts/check_sources.py --live --codes 005918 003095 --output-dir .harness/canary-live
python scripts/run_crawler_load.py --count 500
alembic -c alembic.ini check

cd ..\frontend
npm test
npm run test:typecheck
$env:VITE_DATA_MODE='snapshot'
npm run build
```

部署验收还需 GitHub Actions 的测试与 Pages workflow 成功，以及目标 URL 实际读取快照；本文件在发布完成前不把工作树或本地构建标成线上完成。

## 本次发布前记录

- 后端：`python -m pytest -q`，920 passed；临时 SQLite 上 `alembic upgrade head`、`alembic check` 与 `alembic downgrade base` 通过；PostgreSQL offline SQL 验证两个延迟外键的创建/删除，但不替代真实 PostgreSQL。
- 前端：168 tests passed，测试类型检查通过，`VITE_DATA_MODE=snapshot` 生产构建通过；snapshot 首页和详情均验证不会读取或显示浏览器本地持仓。
- VS Code 扩展：36 tests passed。
- Pages 产物：v6-final `public/data` 与 snapshot 生产构建的 `dist/data` SHA-256 均为 `91CAE97C2078F89428873CC066A8C1A4325E9CCEDCAAF3CACC6C1B7417D960BD`；workflow 强制 snapshot 模式并检查文件存在。
- Compose：`docker compose config --quiet` 通过；Docker daemon 不可连接，因此没有容器运行证据。
