# Shopee AI 数据工程 JD—项目证据矩阵

本矩阵映射用户提供的 2026-09-19 JD。它是学习导航，不代表年限、生产规模或招聘要求已经满足；每一项都标出仍缺的证据。

| JD 能力 | 本项目产物 | 已有证据 | 仍需补齐 |
| --- | --- | --- | --- |
| 分布式网页采集、动态解析 | Celery/Redis 队列、HTTP/Playwright worker、registry、dynamic-lab | 离线队列语义；真实 Chromium JS/懒加载/iframe | Compose 内两 worker + Postgres/Redis 故障恢复 |
| Agent 协作与语义修复 | incident、repair pack、只读工具、`codex/repair/` 范围门禁 | 失败 artifact、diff/回放/canary 清单与 Git 绕过测试 | 完整破坏—候选补丁—人工批准演练；不得自动发布 |
| AI 数据采集与质量 | artifact/observation/record 分离、质量门、NDJSON/Parquet | 完整性、新鲜度、范围、重复、目标绑定、版本 provenance | 多模态/图像与真实大规模语料不在当前范围 |
| 端到端数据链路 | Source Registry 到版本化 Dataset/API/Pages snapshot | 005918/003095 真实 canary；脱敏只读快照 | 持续运行、版本回滚和长期来源许可复审 |
| 标准化与可观测性 | schema/parser version、Prometheus metrics、OTel/Grafana profile | 离线指标与 Compose config | 实际 Compose trace/dashboard 截图与告警演练 |
| HTTP/HTTPS、DNS、网页加载 | [协议实验](labs/01-http-dns-tls-cors-jsonp.md)、错误分类、受限 headers | JSONP 失效 200 HTML、502、GBK、超时的真实证据 | DNS/TLS 故障实验记录 |
| 浏览器自动化 | [Playwright 实验](labs/03-playwright-dynamic-parsing.md) | 本地动态站 4 条记录和 artifact | 获批准的公开动态源；当前业务来源均优先 HTTP |
| 队列/消息系统 | Celery、Redis broker/backend、lease、requeue | 重复投递、抓取后崩溃、毒任务离线测试 | 真实 Redis 重启、多 worker 竞争与吞吐 |
| 关系/非关系存储 | PostgreSQL/Alembic、SQLite 只读迁移、artifact store | migration/check、数量/哈希迁移报告测试 | 真实 Postgres 迁移、备份恢复；Mongo/ES/S3 非当前必要项 |
| 高并发与容量 | `run_crawler_load.py` 500 任务基准 | localhost/SQLite：500 成功、0 重复，记录 p50/p95/RSS | 多进程、真实依赖和受控网络容量曲线 |
| 云原生 | Docker Compose、独立 worker 镜像、可选 observability profile | config 解析 | Docker 服务阻塞；Kubernetes/Airflow/Argo 按计划暂不引入 |
| LLM/AIGC 数据链路 | 可追溯导出、质量拒绝、Agent repair contract | 版本化 dataset 与 evidence pack | 标注、训练、评测闭环不在本轮实现范围 |

建议按顺序完成：[协议](labs/01-http-dns-tls-cors-jsonp.md) → [幂等](labs/02-idempotency-at-least-once.md) → [浏览器](labs/03-playwright-dynamic-parsing.md) → [质量与版本](labs/04-data-quality-versioning.md) → [Agent 修复](labs/05-agent-repair.md)。每个实验同时保存命令、指标/trace、失败样本和“尚未验证”的边界。
