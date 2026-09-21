# ADR-001：Python + Celery/Redis/Postgres

**状态：已接受并实现；真实多进程依赖验收待完成。**

## 决策

独立、可重试的抓取任务采用 Python worker、Celery 任务语义、Redis broker 与 PostgreSQL 事实/provenance 存储。任务使用确定性幂等键，任务结果只报告 artifact 与版本标识；业务写入通过唯一约束或 upsert 保护。

## 原因

Python 服务已经有稳定的基金 API 和估值链路，继续使用同一语言可共享契约、解析器与质量逻辑。当前实现已包含 Celery、Redis、PostgreSQL 驱动、Alembic、artifact store、scheduler、HTTP/browser worker 和 Compose 服务；SQLite 仍仅用于本地兼容、离线测试与旧数据迁移输入。

## 后果与验收门

- 需要明确 broker 不可用、重复投递、worker 崩溃、数据库提交失败的处理和观测字段。
- “至少一次”意味着处理函数可重放；不能宣称恰好一次。
- Alembic、worker、监控配置和合成负载已有离线证据；Redis ACL/TLS、备份恢复及真实 PostgreSQL/Redis/Celery 多进程故障恢复仍须在可用 Docker 环境验收。
- `docker compose config`、SQLite、Celery eager 和 localhost 合成负载都不能单独证明真实依赖已部署或具备互联网规模。
- artifact 合同见 [ADR-003](003-artifact-provenance.md)，证据等级与当前缺口见 [验收标准](../acceptance.md)。
