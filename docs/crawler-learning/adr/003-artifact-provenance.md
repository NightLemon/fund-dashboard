# ADR-003：artifact 与 provenance 优先于可变抓取结果

**状态：已接受并实现；生产级保管策略待运行环境验收。**

## 决策

每次成功、拒绝或解析失败的已批准抓取都产生不可变 artifact 引用和 provenance 记录。artifact 至少保存原始字节或受控脱敏副本、SHA-256、content type、状态码、抓取起止时间与大小；provenance 另存 `source_id`、规范化 URL、任务/尝试 ID、解析器版本、输出记录版本、质量门和降级原因。

## 原因

只读 live probe 与冻结 fixture 各自只能证明实时来源和离线解析的一部分，不能互相替代。当前 crawler pipeline 会把批准的响应写入内容寻址 artifact store，并将 run、observation、parser/schema version、quality report 和 normalized record 关联保存；005918/003095 canary 也保留成功、拒绝和降级证据。

## 后果

- 普通 artifact 30 天、故障证据 90 天的保留策略和本地存储路径已定义；生产级加密、备份恢复、访问审计及自动清理仍需在正式运行环境验证。
- 解析器修改须用固定 artifact 回放并比对差异；重新联网不能代替回放。
- 下游只读取 quality gate 已通过的版本；过期、来源撤回或 provenance 不全必须可见地降级。
