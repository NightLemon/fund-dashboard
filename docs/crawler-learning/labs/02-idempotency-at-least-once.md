# Lab 02：幂等与至少一次

**目标（P1，已实现，真实依赖验收待完成）**：验证一次任务投递多次执行仍只形成一个逻辑版本的写入路径。

1. 定义幂等键：`source_id + canonical_url + artifact_sha256 + parser_version`；若业务需要刷新，还须明确时间窗口，不能只用基金代码。
2. 构造“worker 在提交后、确认前崩溃”的情形，重投同一消息。预期是重复尝试可审计、记录版本不重复，而不是声称消息恰好一次。
3. 构造数据库不可用、broker 重投、解析失败和 quality gate 拒绝；分别记录重试类别、上限、死信/停止结果。
4. 用同一个保存 artifact 回放两次，比较输出版本和 provenance；对 `005918`、`003095` 不固定任何估值数值。

**通过条件**：集成环境展示至少一次投递后的无重复逻辑写入，并留下任务/attempt ID。

**当前状态**：仓库已实现 Celery/Redis/PostgreSQL、任务 lease、幂等约束、重试与失败重放，并以 SQLite/Celery eager 故障用例验证重复投递、抓取后崩溃和毒任务。`compose.yaml` 也定义了两个队列 worker 与迁移服务；但当前机器无法连接 Docker daemon，尚未取得真实 PostgreSQL/Redis/Celery 多进程下的 worker 竞争、依赖重启和 redelivery 证据。离线测试、SQLite、Compose 配置和绿色 CI 均不能替代该验收。
