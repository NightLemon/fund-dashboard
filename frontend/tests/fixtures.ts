import type { FundView } from "../src/api/types";

export function publishedFund(overrides: Partial<FundView> = {}): FundView {
  return {
    code: "110011", name: "测试基金", fund_type: "混合型",
    base_nav: 4.1192, base_nav_date: "2026-09-09", published_change_pct: -0.63,
    estimated_nav: null, estimated_change_pct: null, updated_at: null,
    data_source: "eastmoney-history", is_degraded: true,
    data_message: "实时估值不可用。当前显示基金已公布净值，非实时估值。",
    ...overrides,
  };
}