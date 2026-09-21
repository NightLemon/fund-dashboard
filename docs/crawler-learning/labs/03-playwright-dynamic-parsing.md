# Lab 03：Playwright 动态解析

**目标（P2，已实现本地实验）**：只在合规且 HTTP 不能取得必需公开数据时，以最小浏览器能力获得可回放 artifact。

1. 先提交 HTTP 尝试的 URL、状态、缺失字段和来源政策批准号；403、登录、验证码、robots 禁止或条款不允许时立即停止，不能升级浏览器。
2. 对批准的动态页固定浏览器版本、入口 URL、等待条件和允许的网络域名；拦截非白名单请求并限制并发、页面数和超时。
3. 保存 DOM/网络响应 artifact、截图（若无敏感信息）、解析器版本和时间。DOM selector 不得作为唯一 provenance。
4. 修改一个 selector 或响应 schema，展示回放失败、质量门拒绝和人工修复流程。

**通过条件**：浏览器运行对公开、政策批准的真实源产生可回放 artifact，且 HTTP 失败理由和停止规则完整。

**当前状态**：后端已声明并运行 Playwright；`backend/.harness/dynamic-lab-live/report.json` 记录了真实 Chromium 对本地实验站的 JS、懒加载和 iframe 采集，共 4 条 accepted 记录。浏览器崩溃、超时和 DOM 变化另有离线故障用例。尚无需要升级浏览器且经政策批准的公开真实源，因此不能把本地实验站描述为互联网来源验收。
