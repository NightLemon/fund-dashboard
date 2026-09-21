import { describe, expect, it } from "vitest";
import { buildPortfolioView } from "../src/api/portfolio";
import { publishedFund } from "./fixtures";

const positions = [
  { fund_code: "110011", shares: 100, avg_cost: 4 },
  { fund_code: "000001", shares: 200, avg_cost: 2 },
];

describe("portfolio valuation", () => {
  it("does not compare partial value with total cost", () => {
    const result = buildPortfolioView(positions, new Map(), [publishedFund()]);
    expect(result.total_cost).toBe(800);
    expect(result.positions[0].current_value).toBeCloseTo(411.92);
    expect(result.positions[0].profit_loss).toBeCloseTo(11.92);
    expect(result.positions[1].current_value).toBeNull();
    expect(result.total_value).toBeNull();
    expect(result.total_profit_loss).toBeNull();
    expect(result.total_profit_loss_pct).toBeNull();
    expect(result.missing_nav_codes).toEqual(["000001"]);
    expect(result.positions[0]).toMatchObject({ nav_source: "eastmoney-history", nav_date: "2026-09-09", is_estimated: false });
  });

  it("allows complete mixed-source valuation but flags published/differing dates", () => {
    const result = buildPortfolioView(positions, new Map(), [publishedFund(), publishedFund({
      code: "000001", estimated_nav: 2.2, estimated_change_pct: 0,
      updated_at: "2026-09-09 14:00", data_source: "fundgz", is_degraded: false,
    })]);
    expect(result.total_value).toBeCloseTo(851.92);
    expect(result.total_profit_loss).toBeCloseTo(51.92);
    expect(result.total_profit_loss_pct).toBeCloseTo(6.49);
    expect(result.uses_published_nav).toBe(true);
    expect(result.missing_nav_codes).toEqual([]);
    expect(result.positions[1].is_estimated).toBe(true);
    expect(result.positions[1].nav_date).toBe("2026-09-09 14:00");
  });

  it("uses a non-degraded holdings-model estimate with its source and timestamp", () => {
    const result = buildPortfolioView([positions[0]], new Map(), [publishedFund({
      estimated_nav: 4.2, estimated_change_pct: 1.96,
      updated_at: "2026-09-21 10:20:02", data_source: "holdings-model", is_degraded: false,
      data_message: "披露持仓模型估值，仅供参考",
    })]);
    expect(result.total_value).toBeCloseTo(420);
    expect(result.positions[0]).toMatchObject({
      current_nav: 4.2,
      nav_source: "holdings-model",
      nav_date: "2026-09-21 10:20:02",
      is_estimated: true,
    });
  });

  it.each([null, 0, -1, NaN, Infinity])("treats invalid NAV %j as missing, not zero value", (nav) => {
    const result = buildPortfolioView([positions[0]], new Map(), [publishedFund({ base_nav: nav })]);
    expect(result.total_value).toBeNull();
    expect(result.total_profit_loss).toBeNull();
  });

  it("cannot value published NAV without its date", () => {
    const result = buildPortfolioView([positions[0]], new Map(), [publishedFund({ base_nav_date: null })]);
    expect(result.total_value).toBeNull();
  });

  it("an empty portfolio has zero cost/value but no percentage return", () => {
    expect(buildPortfolioView([], new Map(), [])).toMatchObject({
      total_cost: 0, total_value: 0, total_profit_loss: 0, total_profit_loss_pct: null, missing_nav_codes: [],
    });
  });
});
