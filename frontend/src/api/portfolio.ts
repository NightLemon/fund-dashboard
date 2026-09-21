import type { FundView, PortfolioView, Position, PositionView } from "./types";
import { parseNav } from "./validation";

export function buildPortfolioView(
  positions: Position[],
  fundNames: Map<string, string>,
  funds: FundView[]
): PortfolioView {
  const fundMap = new Map(funds.map((fund) => [fund.code, fund]));
  const items: PositionView[] = positions.map((p) => {
    const fund = fundMap.get(p.fund_code);
    const isEstimated = !!fund && !fund.is_degraded && fund.data_source === "fundgz" &&
      parseNav(fund.estimated_nav) !== null && !!fund.updated_at;
    const isPublished = fund?.data_source === "eastmoney-history" || fund?.data_source === "eastmoney-search";
    const nav = isEstimated ? parseNav(fund?.estimated_nav)
      : isPublished && fund?.base_nav_date ? parseNav(fund.base_nav) : null;
    const cost_value = p.shares * p.avg_cost;
    const value = nav !== null ? p.shares * nav : null;
    const current_value = value !== null && Number.isFinite(value) ? value : null;
    const profit_loss = current_value !== null ? current_value - cost_value : null;
    return {
      ...p,
      fund_name: fund?.name ?? fundNames.get(p.fund_code) ?? p.fund_code,
      cost_value,
      current_nav: nav,
      nav_source: nav !== null && fund ? fund.data_source : "unavailable",
      nav_date: nav !== null && fund ? (isEstimated ? fund.updated_at : fund.base_nav_date) : null,
      is_estimated: isEstimated,
      data_message: fund?.data_message ?? (nav === null ? "暂无有效净值，无法计算市值与盈亏" : null),
      current_value,
      profit_loss,
      profit_loss_pct: profit_loss !== null && cost_value > 0 ? profit_loss / cost_value * 100 : null,
    };
  });
  const total_cost = items.reduce((sum, item) => sum + item.cost_value, 0);
  const missing_nav_codes = items.filter((item) => item.current_value === null).map((item) => item.fund_code);
  const value = items.reduce((sum, item) => sum + (item.current_value ?? 0), 0);
  // Never compare a partial market value with the cost of ALL positions.
  const total_value = !missing_nav_codes.length && Number.isFinite(value) ? value : null;
  const total_profit_loss = total_value !== null ? total_value - total_cost : null;
  return {
    positions: items,
    total_cost,
    total_value,
    total_profit_loss,
    total_profit_loss_pct: total_profit_loss !== null && total_cost > 0 ? total_profit_loss / total_cost * 100 : null,
    missing_nav_codes,
    uses_published_nav: items.some((item) => item.current_nav !== null && !item.is_estimated),
  };
}