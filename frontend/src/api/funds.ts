/** Tracked funds stay in localStorage; published NAV never becomes an estimate. */
import {
  getTrackedFunds,
  addTrackedFund,
  removeTrackedFund,
} from "../storage/localStorage";
import {
  fetchFundEstimation,
  fetchHoldingsEstimation,
  fetchPublishedNav,
  fetchTrackingIndexEstimation,
  searchFundsRemote,
} from "./eastmoney";
import { chinaToday, errorMessage, requireFundCode } from "./validation";
import type { FundView, FundSearchResult } from "./types";
import { getSnapshot, isSnapshotDataMode } from "./snapshot";

type Quote = Omit<FundView, "code" | "name" | "fund_type">;
const inFlight = new Map<string, Promise<Quote>>();
const cache = new Map<string, { value: Quote; expires: number }>();

async function loadQuote(
  code: string,
  fundName?: string | null,
  fundType?: string | null
): Promise<Quote> {
  let estimationError: unknown;
  try {
    const est = await fetchFundEstimation(code);
    return {
      base_nav: est.published_nav,
      base_nav_date: est.published_date,
      published_change_pct: null,
      estimated_nav: est.nav,
      estimated_change_pct: est.change_pct,
      updated_at: est.time,
      data_source: "fundgz",
      is_degraded: false,
      data_message: null,
    };
  } catch (error) {
    estimationError = error;
  }
  const unavailableEstimate = {
    estimated_nav: null,
    estimated_change_pct: null,
    updated_at: null,
    is_degraded: true,
  };
  try {
    const published = await fetchPublishedNav(code);
    try {
      const model = await fetchTrackingIndexEstimation(code, published, fundName, fundType);
      return {
        base_nav: published.nav,
        base_nav_date: published.date,
        published_change_pct: published.change_pct,
        estimated_nav: model.nav,
        estimated_change_pct: model.change_pct,
        updated_at: model.time,
        data_source: "tracking-index",
        is_degraded: false,
        data_message: `模型估值：${model.index_name}（${model.index_code}）当日涨跌 ${model.index_change_pct.toFixed(2)}%，` +
          `按基准权重 ${model.exposure_pct.toFixed(2)}% 作用于 ${published.date} 已公布净值。` +
          `该结果不是基金公司公布净值，仅供参考${model.metadata_source === "fund-name" ? "；跟踪标的由基金名称识别" : ""}。`,
      };
    } catch (indexModelError) {
      const holdingsEligible = Boolean(fundType?.includes("偏股")) ||
        Boolean(fundType?.includes("股票型") && !fundType.includes("指数"));
      if (!holdingsEligible) {
        return {
          ...unavailableEstimate,
          base_nav: published.nav,
          base_nav_date: published.date,
          published_change_pct: published.change_pct,
          data_source: published.source,
          data_message: `实时估值不可用：${errorMessage(estimationError)}。` +
            `跟踪指数模型不可用：${errorMessage(indexModelError)}。当前显示基金已公布净值，非实时估值。`,
        };
      }
      try {
        const model = await fetchHoldingsEstimation(code, published);
        return {
          base_nav: published.nav,
          base_nav_date: published.date,
          published_change_pct: published.change_pct,
          estimated_nav: model.nav,
          estimated_change_pct: model.change_pct,
          updated_at: model.time,
          data_source: "holdings-model",
          is_degraded: false,
          data_message: model.method === "disclosed-weights"
            ? `持仓模型估值：按 ${model.holdings_date} 披露的前 ${model.holdings_count} 大股票实际权重，` +
              `覆盖基金净值 ${model.coverage_pct.toFixed(2)}%，未披露资产按 0 涨跌计算，并作用于 ${published.date} 已公布净值。` +
              "实际持仓可能已变化，该结果不是基金公司公布净值，仅供参考。"
            : `持仓代理估值：使用 ${model.holdings_date} 公开资料列出的前 ${model.holdings_count} 大股票，` +
              `以等权代表披露的股票仓位 ${model.coverage_pct.toFixed(2)}%，并作用于 ${published.date} 已公布净值。` +
              "上游未向浏览器提供实际个股权重，实际持仓也可能已变化；该结果不是基金公司公布净值，仅供参考。",
        };
      } catch (holdingsModelError) {
        return {
          ...unavailableEstimate,
          base_nav: published.nav,
          base_nav_date: published.date,
          published_change_pct: published.change_pct,
          data_source: published.source,
          data_message: `实时估值不可用：${errorMessage(estimationError)}。` +
            `跟踪指数模型不可用：${errorMessage(indexModelError)}。` +
            `持仓模型不可用：${errorMessage(holdingsModelError)}。当前显示基金已公布净值，非实时估值。`,
        };
      }
    }
  } catch (error) {
    return {
      ...unavailableEstimate,
      base_nav: null,
      base_nav_date: null,
      published_change_pct: null,
      data_source: "unavailable",
      data_message: `实时估值不可用：${errorMessage(estimationError)}；${errorMessage(error)}`,
    };
  }
}

function getQuote(code: string, fundName?: string | null, fundType?: string | null): Promise<Quote> {
  const cached = cache.get(code);
  if (cached && Date.now() < cached.expires &&
      (cached.value.estimated_nav === null || cached.value.updated_at?.slice(0, 10) === chinaToday())) {
    return Promise.resolve(cached.value);
  }
  const existing = inFlight.get(code);
  if (existing) return existing;
  const request = loadQuote(code, fundName, fundType).then((value) => {
    cache.set(code, { value, expires: Date.now() + 15_000 });
    return value;
  }).finally(() => { inFlight.delete(code); });
  inFlight.set(code, request);
  return request;
}

export async function getFunds(): Promise<FundView[]> {
  if (isSnapshotDataMode()) return (await getSnapshot()).funds;
  return Promise.all(getTrackedFunds().map(async (fund) => ({
    ...fund,
    ...await getQuote(fund.code, fund.name, fund.fund_type),
  })));
}

export async function getFund(code: string): Promise<FundView | null> {
  requireFundCode(code);
  if (isSnapshotDataMode()) {
    return (await getSnapshot()).funds.find((fund) => fund.code === code) ?? null;
  }
  let fund = getTrackedFunds().find((item) => item.code === code);
  if (!fund) {
    const hit = (await searchFundsRemote(code)).find((item) => item.code === code);
    if (!hit) return null;
    fund = { code: hit.code, name: hit.name, fund_type: hit.fund_type };
  }
  return { ...fund, ...await getQuote(code, fund.name, fund.fund_type) };
}

export async function addFund(code: string): Promise<void> {
  if (isSnapshotDataMode()) throw new Error("版本化只读快照模式下不能添加基金");
  requireFundCode(code);
  const hit = (await searchFundsRemote(code)).find((item) => item.code === code);
  if (!hit) throw new Error(`未找到代码为 ${code} 的基金，未添加`);
  addTrackedFund({ code, name: hit.name, fund_type: hit.fund_type });
}

export async function removeFund(code: string): Promise<void> {
  if (isSnapshotDataMode()) throw new Error("版本化只读快照模式下不能移除基金");
  removeTrackedFund(code);
}

export async function searchFunds(q: string): Promise<FundSearchResult[]> {
  if (isSnapshotDataMode()) {
    const query = q.trim().toLowerCase();
    if (!query) return [];
    return (await getSnapshot()).funds
      .filter((fund) => fund.code.includes(query) || fund.name.toLowerCase().includes(query))
      .map(({ code, name, fund_type }) => ({ code, name, fund_type }));
  }
  return searchFundsRemote(q);
}
