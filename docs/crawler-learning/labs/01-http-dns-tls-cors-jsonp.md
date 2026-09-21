# Lab 01：HTTP、DNS、TLS、CORS 与 JSONP

**目标（P0）**：把“能打开页面”拆成可验证的网络层事实，且不把浏览器策略误判为来源不可用。

1. 对一个已批准的公开域名记录 DNS 解析、TLS 证书主体/有效期、HTTP 状态、重定向链、content type 和响应 SHA-256；不要提交 cookie、令牌或个人数据。
2. 分别以服务端 HTTP 与浏览器 origin 访问同一资源，记录 CORS 头和实际结果。CORS 阻止是浏览器跨源限制，不证明服务端 URL 不存在。
3. 对 JSONP 记录 callback 名、加载超时、回调是否执行和清理行为。现有前端 JSONP 工具在 `frontend/src/api/jsonp.ts`，相关数据读取在 `frontend/src/api/eastmoney.ts`；阅读/测试它不等于真实跨源合规验收。
4. 产出一份含时间、命令、原始响应指纹和结论的证据包，并按 [来源政策](../source-policy.md) 标注是否允许继续。

**通过条件**：能区分 DNS、TLS、HTTP、CORS、JSONP 各层失败；不因 200 空壳、无回调或未批准来源而记为成功。**未验证边界**：本仓库没有为此 Lab 预置真实来源批准记录。
