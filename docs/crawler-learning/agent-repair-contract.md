# P3 人工合并门禁与证据合同

`backend/scripts/agent_repair_guard.py` 是**只读门禁**：它比较当前 Git 分支与 `--base`，不执行 checkout、commit、merge、push、publish 或任何部署操作。

允许的修复必须在 `codex/repair/` 隔离分支上，且只可触及 crawler adapter/parser 与其对应的 crawler 测试或 fixture。模型、契约、公开 schema、迁移、数据库、权限/配置、基础设施、workflow 与部署文件一律拒绝。输出的稳定 JSON 报告包含分支、基线、文件摘要、违规项和以下必需人工证据：

- 回放前后结果及差异；
- 已批准来源的 canary 观察；
- 风险评估；
- 回滚计划；
- 人工批准记录。

通过门禁仅说明 Git 范围与证据清单满足 P3 人工审阅的前置条件；它**不是**自动修复成功、来源仍获批准、科学数据正确、canary 通过或可发布的证明。人工审阅者必须独立核对证据，才可决定是否合并。
