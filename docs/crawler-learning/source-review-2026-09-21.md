# 公开来源技术复核（2026-09-21）

本记录只说明低频、免登录 canary 的技术边界，不构成法律意见或持续抓取/再分发授权。执行者仍应复核适用条款，并可随时禁用来源。

| 域名 | robots 读取结果 | 当前技术限制 | 结论 |
| --- | --- | --- | --- |
| `fund.eastmoney.com` | `GET /robots.txt` 返回 200；声明 `User-agent: *`，禁止带 `spm=` 的路径及 `aladin` 路径 | 仅固定 catalog/NAV URL；不使用上述路径；HTTPS、无重定向、0.5 req/s | 可进行本次显式低频 canary；持续运行仍需条款复审 |
| `fundf10.eastmoney.com` | `GET /robots.txt` 返回 404 | 仅固定持仓/跟踪资料 URL；HTTPS、无重定向、0.5 req/s | 404 不是许可；仅保留本次显式低频 canary，默认人工复审 |
| `fundgz.1234567.com.cn` | `GET /robots.txt` 返回 404 | 仅 `/js/{六位代码}.js`；请求代码须与响应代码一致；HTTPS、无重定向、0.5 req/s | 404 不是许可；仅保留本次显式低频 canary，默认人工复审 |
| `qt.gtimg.cn` | 本次只读复核未发现登录、cookie 或验证码要求；来源条款仍待人工存档 | 仅 `GET /q={sh|sz}{六位指数代码}`，白名单 secid 映射；GBK full quote；0.5 req/s | 仅本次显式低频 canary；持续运行和再分发仍需条款复审 |

复核时没有登录、cookie、验证码、代理池、付费墙或身份伪装；没有尝试绕过 401/403/429。canary 间隔至少 2 秒，原始响应仅保存在本地 artifact store，Git 只接收脱敏后的基金公开净值快照，不提交完整原始响应。曾候选使用的 `push2.eastmoney.com` 在当前网络连续返回 502，未作为运行时双源回退保留；失败 artifact 仅保存在本地证据目录。

待人工补齐：网站服务条款版本/存档、公开数据再分发范围、复审期限和停止联系人。在这些项目完成前，不应把一次成功 canary 推导成长期许可。
