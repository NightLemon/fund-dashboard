# 前端数据与回归验证

2026-09-21 修复估值后，前端 **156 项回归通过**；包含 `005918` 跟踪指数模型、`003095` 公开持仓模型及浏览器受限时的等权代理、错误/过期/未来行情拒绝、旧 `fund_type` 缺失记录兼容，以及有持仓时拒绝移除基金。此前独立复核见 [2026-09-10 报告](../docs/api-review-2026-09-10.md)。

## 部署

- 保持纯前端 + localStorage，不需要后端或代理。基金列表与持仓仍使用原命名空间。
- 默认构建路径 `/fund-dashboard/`。容器根路径部署在**构建时**设置 `VITE_BASE_PATH=/`，然后构建；运行容器后再设置变量不会改变已构建资源。
- 兼容旧的 `VITE_BASE`，但 `VITE_BASE_PATH` 优先。也支持 Vite 的环境文件。
- 使用 HashRouter，详情链接形如 `/fund-dashboard/#/fund/110011`；GitHub Pages 刷新深层页面无需服务端重写。旧的无哈希深层链接不会自动迁移。

## 数据口径

1. fundgz 只用于有有效当日时间的估算净值；过期估值不冒充当前估值。该上游失效时，有单一跟踪指数且净值基准不超过 7 天的基金，会用当日跟踪指数涨跌和基金基准权重生成明确标注的模型估值。
2. 模型估值使用东方财富基金公开资料的 `INDEXCODE/INDEXNAME/BENCH` 与带当日时间戳的指数行情；响应代码、价格、涨跌幅和时间会交叉校验。若资料接口拒绝浏览器，只允许“明确指数类型或 ETF 联接名称 + 常见指数白名单”回退，且在界面披露由名称识别。它不是基金公司公布净值，界面始终标为“跟踪指数模型估值（非官方净值）”。
3. 单一指数模型不可用时，会尝试用最近 186 天内披露的前十大股票及其当日行情估算。若浏览器能取得实际持仓权重，就按原始净值占比加权且未披露资产按 0 涨跌计算；若上游拒绝浏览器读取权重，则使用公开资料脚本中的前十大股票和股票仓位做等权代理。页面会明确披露日期、仓位及是否未采用实际个股权重，并始终标为“公开持仓模型估值（非官方净值）”。实际持仓可能已经变化。
4. 无法生成任何模型估值时请求东方财富历史净值 JSONP；失败或无有效净值时，再使用精确基金代码搜索的 `FundBaseInfo.DWJZ/FSRQ`。
5. 基金已公布单位净值、日期和公布日涨跌独立保存，绝不填入估值字段。页面标明东方财富转发来源，并不表示直接连接基金公司 API。
6. 固定 JSONP 回调按 `document.currentScript` 隔离请求，同时核对响应代码。脚本加载结束未回调立即失败。首次探测复用、传输故障熔断 60 秒，之后允许自动恢复；报价复用 15 秒，页面 30 秒轮询。
7. 任何一项持仓缺少有效净值，总市值、总盈亏和总收益率均显示 `--`；各项成本仍显示。不同基金的公布日期可能不同，汇总不是实时市值。
8. 搜索网络失败、坏响应和成功无结果分开展示。损坏的本地数据报错但不自动删除，便于用户先备份恢复。

## 本地验证

在前端目录依次运行 `npm ci`、`npm run test:typecheck`、`npm test` 和 `npm run build`。锁文件已同步。

`npm run build:backend` 会按根路径构建到后端静态目录，供本地 FastAPI 使用；只清理该目录中的旧构建产物。容器构建已自动设置根路径，不影响 GitHub Pages 构建。

覆盖 JSONP 网络失败、HTTP 成功但无回调、空 jsonpgz、并发和迟到回调隔离、历史/搜索回退、熔断恢复、数值和日期校验、精确搜索/添加、损坏存储、缺失净值的持仓及界面标签。

**2026-09-09 验证**：106 项前端回归、类型检查和构建通过。真实本地浏览器完成搜索、添加、看板、详情刷新及持仓计算。fundgz 返回 HTML 被浏览器 ORB 拦截；历史净值接口在本地浏览器返回 `ErrCode=-999`（Referer 限制），已验证第三层精确搜索回退成功，110011 显示已公布净值 4.1192、日期 2026-09-09，未伪造涨跌幅。

线上 Pages/容器尚未发布验收。地区网络、MIME、CSP、Referer 限制和服务可用性仍可能变化。JSONP 会执行第三方脚本，不适用于不可信域名。完整报告见 [API 验证报告](../docs/api-audit-2026-09-09.md)。

## 本次修改文件清单

- 数据请求与类型：[src/api/jsonp.ts](src/api/jsonp.ts)、[src/api/eastmoney.ts](src/api/eastmoney.ts)、[src/api/funds.ts](src/api/funds.ts)、[src/api/types.ts](src/api/types.ts)。
- 新增校验及计算：[src/api/validation.ts](src/api/validation.ts)、[src/api/portfolio.ts](src/api/portfolio.ts)。
- 存储及 hooks：[src/storage/localStorage.ts](src/storage/localStorage.ts)、[src/hooks/useFunds.ts](src/hooks/useFunds.ts)、[src/hooks/usePortfolio.ts](src/hooks/usePortfolio.ts)。
- 界面：[src/components/common/FundDataNotice.tsx](src/components/common/FundDataNotice.tsx)、[src/components/dashboard/FundCard.tsx](src/components/dashboard/FundCard.tsx)、[src/components/dashboard/Dashboard.tsx](src/components/dashboard/Dashboard.tsx)、[src/components/detail/FundDetail.tsx](src/components/detail/FundDetail.tsx)、[src/components/manage/FundManager.tsx](src/components/manage/FundManager.tsx)、[src/components/portfolio/Portfolio.tsx](src/components/portfolio/Portfolio.tsx)。
- 入口、配置和依赖：[src/main.tsx](src/main.tsx)、[vite.config.ts](vite.config.ts)、[vitest.config.ts](vitest.config.ts)、[tsconfig.test.json](tsconfig.test.json)、[package.json](package.json)。
- 测试辅助：[tests/setup.ts](tests/setup.ts)、[tests/network.ts](tests/network.ts)、[tests/fixtures.ts](tests/fixtures.ts)。
- 测试用例：[tests/jsonp.test.ts](tests/jsonp.test.ts)、[tests/validation.test.ts](tests/validation.test.ts)、[tests/funds.test.ts](tests/funds.test.ts)、[tests/portfolio.test.ts](tests/portfolio.test.ts)、[tests/storage.test.ts](tests/storage.test.ts)、[tests/ui.test.tsx](tests/ui.test.tsx)、[tests/config.test.ts](tests/config.test.ts)。
- 交接说明：[README.md](README.md)。
