# ADR-002：HTTP 优先，受控升级 Playwright

**状态：已接受并实现；公开真实动态源验收待完成。**

## 决策

默认用 HTTP 获取公开、免登录且政策批准的资源。只有出现可复现的动态渲染缺口，并且来源 robots/条款允许自动访问时，才将特定 URL 模式升级到 Playwright。升级须有浏览器版本、脚本、网络日志、artifact 和退出条件；不能把 Playwright 当作绕过限制的工具。

## 理由与边界

HTTP 更可控、成本更低，也更容易回放。采集域已提供受白名单、超时、资源预算和停止规则约束的 Playwright worker，并将浏览器响应接入同一 artifact、parser 和 quality 链路。本地 dynamic-lab 已用真实 Chromium 验证 JS 渲染、懒加载和 iframe；它是可复现实验站证据，不等于公开真实动态站点或反自动化绕过证据。

## 升级/降级合同

升级请求必须记录 HTTP 失败类别（非 2xx、空壳、缺字段或合法动态必要性），且不得因 403、登录、验证码、反爬提示或 robots 禁止而升级。Playwright 失败、页面结构漂移或超过预算时停止任务，保留原因和 artifact；允许回退到上一次仍在新鲜度窗口内、带 provenance 的已发布数据，否则显式不可用。详见 [来源政策](../source-policy.md)。
