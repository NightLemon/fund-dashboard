/** Public Eastmoney JSONP only; no backend or proxy is required. */
import { jsonp } from "./jsonp";
import {
  chinaToday, errorMessage, isFundCode, isRecord, parseDate, parseNav,
  parseNumber, parseTimestamp, requireFundCode,
} from "./validation";
import type { FundSearchResult } from "./types";

export interface EastmoneyEstimation {
  code: string;
  name: string;
  nav: number;
  change_pct: number | null;
  published_nav: number | null;
  published_date: string | null;
  time: string;
}

export interface PublishedNav {
  nav: number;
  date: string;
  change_pct: number | null;
  source: "eastmoney-history" | "eastmoney-search";
}

export interface TrackingIndexEstimation {
  nav: number;
  change_pct: number;
  time: string;
  index_code: string;
  index_name: string;
  index_change_pct: number;
  exposure_pct: number;
  metadata_source: "fund-metadata" | "fund-name";
}

export interface HoldingsEstimation {
  nav: number;
  change_pct: number;
  time: string;
  holdings_date: string;
  coverage_pct: number;
  holdings_count: number;
  method: "disclosed-weights" | "equal-weight-profile";
}

export interface FundSuggestItem extends FundSearchResult {
  published_nav: number | null;
  published_date: string | null;
}

// Share the first availability probe instead of queueing a timeout for each fund.
// Only transport failures trip the circuit; a fund with empty data cannot block others.
const ESTIMATION_RETRY_MS = 60_000;
let retryAt = 0;
let endpointHealthy = false;
let probe: { code: string; promise: Promise<unknown> } | null = null;
let profileQueue: Promise<void> = Promise.resolve();

interface FundProfileHoldings {
  holdings: Array<{ code: string; secid: string }>;
  holdings_date: string;
  stock_exposure_pct: number;
}

async function fetchJson(
  url: string,
  timeoutMs = 5000,
  callbackName?: string
): Promise<unknown> {
  const controller = new AbortController();
  const timer = window.setTimeout(() => controller.abort(), timeoutMs);
  try {
    const requestUrl = new URL(url, document.baseURI);
    if (callbackName) requestUrl.searchParams.set("callback", callbackName);
    const response = await fetch(requestUrl.href, {
      mode: "cors",
      credentials: "omit",
      cache: "no-store",
      signal: controller.signal,
      headers: { Accept: "application/json" },
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    let text = (await response.text()).replace(/^\uFEFF/, "").trim();
    if (!text || text.length > 256_000) throw new Error("响应为空或过大");
    if (callbackName && !text.startsWith("{")) {
      const prefix = `${callbackName}(`;
      if (!text.startsWith(prefix) || !/\);?$/.test(text)) {
        throw new Error("JSONP 文本响应格式无效");
      }
      text = text.slice(prefix.length).replace(/\);?$/, "");
    }
    return JSON.parse(text) as unknown;
  } catch (error) {
    if (controller.signal.aborted) throw new Error("数据请求超时，请稍后重试");
    throw new Error(`数据请求失败：${errorMessage(error)}`);
  } finally {
    window.clearTimeout(timer);
  }
}

function fetchFundProfileHoldings(code: string): Promise<FundProfileHoldings> {
  const task = profileQueue.catch(() => undefined).then(() => new Promise<FundProfileHoldings>((resolve, reject) => {
    const globals = window as unknown as Record<string, unknown>;
    const script = document.createElement("script");
    let settled = false;
    let timer: number | undefined;
    const cleanup = () => {
      window.clearTimeout(timer);
      script.onload = null;
      script.onerror = null;
      script.remove();
      globals.stockCodesNew = undefined;
      globals.Data_assetAllocation = undefined;
    };
    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(new Error(message));
    };
    globals.stockCodesNew = undefined;
    globals.Data_assetAllocation = undefined;
    script.src = `https://fund.eastmoney.com/pingzhongdata/${code}.js?v=${Date.now()}`;
    script.async = true;
    script.onload = () => {
      if (settled) return;
      const codes = globals.stockCodesNew;
      const allocation = globals.Data_assetAllocation;
      if (!Array.isArray(codes) || !isRecord(allocation) ||
          !Array.isArray(allocation.categories) || !Array.isArray(allocation.series)) {
        fail("基金公开资料缺少持仓或股票仓位");
        return;
      }
      const category = allocation.categories.at(-1);
      const holdingsDate = parseDate(category);
      const stockSeries = allocation.series.find(
        (item: unknown) => isRecord(item) && item.name === "股票占净比" && Array.isArray(item.data)
      );
      const exposure = isRecord(stockSeries) && Array.isArray(stockSeries.data)
        ? parseNumber(stockSeries.data.at(-1)) : null;
      const holdings = codes.map((value: unknown) => {
        if (typeof value !== "string" || !/^[01]\.\d{6}$/.test(value)) return null;
        const [market, stockCode] = value.split(".");
        return { code: stockCode, secid: `${market}.${stockCode}` };
      });
      const age = holdingsDate === null ? NaN
        : Date.parse(`${chinaToday()}T00:00:00Z`) - Date.parse(`${holdingsDate}T00:00:00Z`);
      if (holdings.some((item) => item === null) || holdings.length < 3 || holdings.length > 10 ||
          new Set(holdings.map((item) => item!.code)).size !== holdings.length) {
        fail("基金公开资料的前十大股票无效");
        return;
      }
      if (holdingsDate === null || !Number.isFinite(age) || age < 0 || age > 186 * 24 * 60 * 60 * 1000) {
        fail("基金公开持仓日期过旧或无效");
        return;
      }
      if (exposure === null || exposure < 20 || exposure > 100.5) {
        fail("基金公开资料的股票仓位无效");
        return;
      }
      settled = true;
      const result = {
        holdings: holdings as Array<{ code: string; secid: string }>,
        holdings_date: holdingsDate,
        stock_exposure_pct: exposure,
      };
      cleanup();
      resolve(result);
    };
    script.onerror = () => fail("基金公开资料脚本加载失败");
    timer = window.setTimeout(() => fail("基金公开资料脚本加载超时"), 5000);
    document.head.appendChild(script);
  }));
  profileQueue = task.then(() => undefined, () => undefined);
  return task;
}

async function requestEstimation(code: string): Promise<unknown> {
  try {
    const data = await jsonp({
      url: `https://fundgz.1234567.com.cn/js/${code}.js?rt=${Date.now()}`,
      globalName: "jsonpgz",
      timeoutMs: 3500,
    });
    endpointHealthy = true;
    retryAt = 0;
    return data;
  } catch (error) {
    endpointHealthy = false;
    retryAt = Date.now() + ESTIMATION_RETRY_MS;
    throw error;
  }
}

export async function fetchFundEstimation(code: string): Promise<EastmoneyEstimation> {
  requireFundCode(code);
  if (Date.now() < retryAt) {
    throw new Error("估值接口暂不可用，已短暂熔断，将自动重试");
  }
  let raw: unknown;
  if (!endpointHealthy) {
    if (!probe) {
      const promise = requestEstimation(code).finally(() => { probe = null; });
      probe = { code, promise };
    }
    const active = probe;
    const result = await active.promise;
    raw = active.code === code ? result : await requestEstimation(code);
  } else {
    raw = await requestEstimation(code);
  }
  if (!isRecord(raw)) throw new Error("估值接口返回空数据或无效数据");
  if (raw.fundcode !== code) throw new Error("估值响应基金代码不匹配");
  const nav = parseNav(raw.gsz);
  const time = parseTimestamp(raw.gztime);
  if (nav === null || time === null) throw new Error("该基金暂无有效估值或估值时间");
  const date = parseDate(raw.jzrq);
  if (time.slice(0, 10) !== chinaToday() || (date && date >= time.slice(0, 10))) {
    throw new Error("估值已过期或当日净值已公布，改用已公布净值");
  }
  const publishedNav = parseNav(raw.dwjz);
  return {
    code,
    name: typeof raw.name === "string" ? raw.name.trim() : code,
    nav,
    change_pct: parseNumber(raw.gszzl),
    published_nav: date ? publishedNav : null,
    published_date: publishedNav !== null ? date : null,
    time,
  };
}

export async function searchFundsRemote(query: string): Promise<FundSuggestItem[]> {
  const q = query.trim();
  if (!q) return [];
  let raw: unknown;
  try {
    raw = await jsonp({
      url: `https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key=${encodeURIComponent(q)}`,
      callbackParam: "callback",
    });
  } catch (error) {
    throw new Error(`基金搜索失败：${errorMessage(error)}`);
  }
  if (!isRecord(raw) || !Array.isArray(raw.Datas) ||
      (raw.ErrCode !== undefined && raw.ErrCode !== 0 && raw.ErrCode !== "0")) {
    throw new Error("基金搜索返回无效数据，请稍后重试");
  }
  return raw.Datas.map((item: unknown) => {
    if (!isRecord(item) || !isFundCode(item.CODE) ||
        typeof item.NAME !== "string" || !item.NAME.trim()) {
      throw new Error("基金搜索返回的数据缺少有效基金代码或名称");
    }
    const base = isRecord(item.FundBaseInfo) ? item.FundBaseInfo : {};
    const type = base.FTYPE ?? item.FTYPE;
    return {
      code: item.CODE,
      name: item.NAME.trim(),
      fund_type: typeof type === "string" ? type : null,
      published_nav: parseNav(base.DWJZ),
      published_date: parseDate(base.FSRQ),
    };
  });
}

export async function fetchPublishedNav(code: string): Promise<PublishedNav> {
  requireFundCode(code);
  let historyError: unknown;
  try {
    const raw = await jsonp({
      url: `https://api.fund.eastmoney.com/f10/lsjz?fundCode=${code}&pageIndex=1&pageSize=3`,
      callbackParam: "callback",
    });
    if (!isRecord(raw) || (raw.ErrCode !== 0 && raw.ErrCode !== "0") ||
        !isRecord(raw.Data) || !Array.isArray(raw.Data.LSJZList)) {
      throw new Error("历史净值接口返回无效数据");
    }
    const rows: PublishedNav[] = [];
    for (const row of raw.Data.LSJZList) {
      if (!isRecord(row)) continue;
      const nav = parseNav(row.DWJZ);
      const date = parseDate(row.FSRQ);
      if (nav === null || date === null) continue;
      rows.push({ nav, date, change_pct: parseNumber(row.JZZZL), source: "eastmoney-history" });
    }
    rows.sort((a, b) => b.date.localeCompare(a.date));
    if (!rows.length) throw new Error("历史净值接口暂无有效的已公布净值");
    return rows[0];
  } catch (error) {
    historyError = error;
  }

  try {
    const hit = (await searchFundsRemote(code)).find((item) => item.code === code);
    if (!hit || hit.published_nav === null || hit.published_date === null) {
      throw new Error("精确搜索未返回该基金有效的已公布净值");
    }
    return {
      nav: hit.published_nav,
      date: hit.published_date,
      change_pct: null,
      source: "eastmoney-search",
    };
  } catch (error) {
    throw new Error(`已公布净值获取失败：${errorMessage(historyError)}；${errorMessage(error)}`);
  }
}

function quoteTimestamp(value: unknown): string | null {
  const seconds = parseNumber(value);
  if (seconds === null || !Number.isInteger(seconds) || seconds <= 0) return null;
  const milliseconds = seconds * 1000;
  // Provider and client clocks can differ slightly; tolerate at most two
  // minutes while still rejecting genuinely future-dated quotes.
  if (!Number.isSafeInteger(milliseconds) || milliseconds > Date.now() + 2 * 60 * 1000) return null;
  const chinaTime = new Date(milliseconds + 8 * 60 * 60 * 1000);
  if (!Number.isFinite(chinaTime.getTime())) return null;
  const text = chinaTime.toISOString().slice(0, 19).replace("T", " ");
  return text.slice(0, 10) === chinaToday() ? text : null;
}

function indexMarket(code: string): "0" | "1" {
  // Eastmoney uses Shenzhen market 0 for SZSE/Guozheng index families. CSI
  // and SSE index families (including 000300) use Shanghai market 1.
  return /^(?:399|980|990)/.test(code) ? "0" : "1";
}

function stockMarket(code: string, market: unknown): "0" | "1" {
  if (market === "0" || market === 0) return "0";
  if (market === "1" || market === 1) return "1";
  if (/^(?:60|68|90)/.test(code)) return "1";
  if (/^(?:00|30|20)/.test(code)) return "0";
  throw new Error(`暂不支持持仓证券 ${code} 的交易市场`);
}

function validateModelBase(published: PublishedNav): void {
  if (published.date >= chinaToday()) {
    throw new Error("当日净值已公布，无需继续模型估值");
  }
  const baseAge = Date.parse(`${chinaToday()}T00:00:00Z`) - Date.parse(`${published.date}T00:00:00Z`);
  if (!Number.isFinite(baseAge) || baseAge < 0 || baseAge > 7 * 24 * 60 * 60 * 1000) {
    throw new Error("已公布净值日期过旧，不能作为当日模型基准");
  }
}

function benchmarkExposure(benchmark: unknown, indexName: string): number {
  if (typeof benchmark !== "string") return 100;
  const escaped = indexName.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = benchmark.match(new RegExp(
    `${escaped}(?:收益率)?\\s*[*×xX]\\s*(\\d+(?:\\.\\d+)?)\\s*%`
  ));
  const exposure = match ? Number(match[1]) : 100;
  if (!Number.isFinite(exposure) || exposure <= 0 || exposure > 100) {
    throw new Error("跟踪指数基准权重无效");
  }
  return exposure;
}

const INDEX_NAME_FALLBACKS: ReadonlyArray<readonly [string, string, string]> = [
  ["中证1000", "000852", "中证1000指数"],
  ["中证A500", "000510", "中证A500指数"],
  ["沪深300", "000300", "沪深300指数"],
  ["中证500", "000905", "中证500指数"],
  ["上证50", "000016", "上证50指数"],
  ["科创50", "000688", "科创50指数"],
  ["创业板", "399006", "创业板指数"],
  ["深证成指", "399001", "深证成指"],
];

function inferIndexFromFundName(
  fundName: string | null | undefined,
  fundType: string | null | undefined
) {
  if (!fundName) return null;
  const isStrongIndexIdentity = Boolean(fundType?.includes("指数")) || /ETF.*联接|ETF联接/.test(fundName);
  if (!isStrongIndexIdentity) return null;
  const match = INDEX_NAME_FALLBACKS.find(([needle]) => fundName.includes(needle));
  if (!match) return null;
  const [, code, name] = match;
  return {
    code,
    name,
    // ETF feeder benchmarks conventionally assign 95% to their tracked index.
    // This is only a fallback when the authoritative metadata call is blocked.
    exposurePct: /ETF.*联接|ETF联接/.test(fundName) ? 95 : 100,
  };
}

/**
 * Estimate an index fund from its latest published NAV and current tracking
 * index return. This is deliberately a labelled model, not an official NAV.
 */
export async function fetchTrackingIndexEstimation(
  code: string,
  published: PublishedNav,
  fallbackFundName?: string | null,
  fallbackFundType?: string | null
): Promise<TrackingIndexEstimation> {
  requireFundCode(code);
  validateModelBase(published);

  let indexCode = "";
  let indexName = "";
  let exposurePct = 0;
  let metadataSource: TrackingIndexEstimation["metadata_source"] = "fund-metadata";
  let metadataError: unknown;
  try {
    const metadata = await fetchJson(
      "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNDetailInformation" +
        `?FCODE=${code}&deviceid=fund-dashboard&plat=Web&product=EFund&version=1`,
      5000,
      "fundDashboardCallback"
    );
    if (!isRecord(metadata)) throw new Error("基金跟踪指数资料不是有效对象");
    if (metadata.ErrCode !== 0 && metadata.ErrCode !== "0") {
      const status = typeof metadata.ErrCode === "string" || typeof metadata.ErrCode === "number"
        ? String(metadata.ErrCode) : "missing";
      throw new Error(`基金跟踪指数资料返回错误状态（${status}）`);
    }
    if (!isRecord(metadata.Datas)) throw new Error("基金跟踪指数资料缺少详情");
    if (metadata.Datas.FCODE !== code) throw new Error("基金跟踪指数资料代码不匹配");
    const detail = metadata.Datas;
    indexCode = typeof detail.INDEXCODE === "string" ? detail.INDEXCODE.trim() : "";
    indexName = typeof detail.INDEXNAME === "string" ? detail.INDEXNAME.trim() : "";
    if (!isFundCode(indexCode) || !indexName || indexName === "--") {
      throw new Error("该基金未提供可用于模型估值的单一跟踪指数");
    }
    exposurePct = benchmarkExposure(detail.BENCH ?? detail.PERFCMP, indexName);
  } catch (error) {
    metadataError = error;
  }
  if (metadataError) {
    const inferred = inferIndexFromFundName(fallbackFundName, fallbackFundType);
    if (!inferred) throw metadataError;
    indexCode = inferred.code;
    indexName = inferred.name;
    exposurePct = inferred.exposurePct;
    metadataSource = "fund-name";
  }
  const secid = `${indexMarket(indexCode)}.${indexCode}`;
  const quote = await fetchJson(
    "https://push2.eastmoney.com/api/qt/stock/get" +
      `?secid=${secid}&fields=f57,f58,f43,f60,f170,f86`
  );
  if (!isRecord(quote) || quote.rc !== 0 || !isRecord(quote.data)) {
    throw new Error("跟踪指数行情返回无效数据");
  }
  const data = quote.data;
  if (data.f57 !== indexCode || typeof data.f58 !== "string" || !data.f58.trim()) {
    throw new Error("跟踪指数行情代码不匹配");
  }
  const latest = parseNumber(data.f43);
  const previous = parseNumber(data.f60);
  const reported = parseNumber(data.f170);
  const time = quoteTimestamp(data.f86);
  if (latest === null || previous === null || latest <= 0 || previous <= 0 ||
      reported === null || time === null) {
    throw new Error("跟踪指数暂无有效的当日行情或行情时间");
  }
  const indexChangePct = reported / 100;
  const calculatedChange = (latest / previous - 1) * 100;
  if (Math.abs(indexChangePct) > 30 || Math.abs(indexChangePct - calculatedChange) > 0.05) {
    throw new Error("跟踪指数行情涨跌幅校验失败");
  }
  const changePct = indexChangePct * exposurePct / 100;
  const nav = published.nav * (1 + changePct / 100);
  if (!Number.isFinite(nav) || nav <= 0 || !Number.isFinite(changePct)) {
    throw new Error("跟踪指数模型估值计算失败");
  }
  return {
    nav,
    change_pct: changePct,
    time,
    index_code: indexCode,
    index_name: indexName,
    index_change_pct: indexChangePct,
    exposure_pct: exposurePct,
    metadata_source: metadataSource,
  };
}

/**
 * Estimate a managed fund from its latest disclosed top holdings. Uncovered
 * assets contribute zero; the disclosed weights are deliberately not scaled
 * up to 100%, so the model does not invent exposure that was never disclosed.
 */
export async function fetchHoldingsEstimation(
  code: string,
  published: PublishedNav
): Promise<HoldingsEstimation> {
  requireFundCode(code);
  validateModelBase(published);

  let holdings: Array<{ code: string; secid: string; weight: number }> = [];
  let holdingsDate = "";
  let coveragePct = 0;
  let method: HoldingsEstimation["method"] = "disclosed-weights";
  try {
    const raw = await fetchJson(
      "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNInverstPosition" +
        `?FCODE=${code}&deviceid=fund-dashboard&plat=Web&product=EFund&version=1`,
      5000,
      "fundDashboardCallback"
    );
    if (!isRecord(raw)) throw new Error("基金持仓资料不是有效对象");
    if (raw.ErrCode !== 0 && raw.ErrCode !== "0") {
      const status = typeof raw.ErrCode === "string" || typeof raw.ErrCode === "number"
        ? String(raw.ErrCode) : "missing";
      throw new Error(`基金持仓资料返回错误状态（${status}）`);
    }
    if (!isRecord(raw.Datas) || !Array.isArray(raw.Datas.fundStocks)) {
      throw new Error("基金持仓资料缺少股票明细");
    }
    const date = parseDate(raw.Expansion);
    if (date === null) throw new Error("基金持仓资料缺少有效披露日期");
    holdingsDate = date;
    holdings = raw.Datas.fundStocks.map((item: unknown) => {
      if (!isRecord(item) || !isFundCode(item.GPDM) ||
          typeof item.GPJC !== "string" || !item.GPJC.trim()) {
        throw new Error("基金持仓包含无效证券代码或名称");
      }
      const weight = parseNumber(item.JZBL);
      if (weight === null || weight <= 0 || weight > 20) {
        throw new Error(`基金持仓 ${item.GPDM} 的净值占比无效`);
      }
      return { code: item.GPDM, weight, secid: `${stockMarket(item.GPDM, item.NEWTEXCH)}.${item.GPDM}` };
    });
    coveragePct = holdings.reduce((sum, item) => sum + item.weight, 0);
  } catch {
    const profile = await fetchFundProfileHoldings(code);
    holdingsDate = profile.holdings_date;
    coveragePct = profile.stock_exposure_pct;
    const equalWeight = coveragePct / profile.holdings.length;
    holdings = profile.holdings.map((item) => ({ ...item, weight: equalWeight }));
    method = "equal-weight-profile";
  }
  const holdingsAge = Date.parse(`${chinaToday()}T00:00:00Z`) - Date.parse(`${holdingsDate}T00:00:00Z`);
  if (!Number.isFinite(holdingsAge) || holdingsAge < 0 || holdingsAge > 186 * 24 * 60 * 60 * 1000) {
    throw new Error("基金披露持仓过旧，不能用于模型估值");
  }
  if (holdings.length < 3 || holdings.length > 10 ||
      new Set(holdings.map((item) => item.code)).size !== holdings.length) {
    throw new Error("基金披露持仓数量不足或包含重复证券");
  }
  if (!Number.isFinite(coveragePct) || coveragePct < 20 || coveragePct > 100.5) {
    throw new Error("基金持仓覆盖率不足或无效");
  }

  const quote = await fetchJson(
    "https://push2.eastmoney.com/api/qt/ulist.np/get" +
      `?fltt=2&invt=2&fields=f12,f14,f2,f3,f18,f124&secids=${encodeURIComponent(holdings.map((item) => item.secid).join(","))}`
  );
  if (!isRecord(quote) || quote.rc !== 0 || !isRecord(quote.data) || !Array.isArray(quote.data.diff)) {
    throw new Error("持仓股票行情返回无效数据");
  }
  const quotes = new Map<string, { change: number; time: string }>();
  for (const item of quote.data.diff) {
    if (!isRecord(item) || !isFundCode(item.f12)) continue;
    const latest = parseNav(item.f2);
    const previous = parseNav(item.f18);
    const change = parseNumber(item.f3);
    const time = quoteTimestamp(item.f124);
    if (latest === null || previous === null || change === null || time === null) continue;
    const calculated = (latest / previous - 1) * 100;
    if (Math.abs(change) > 31 || Math.abs(change - calculated) > 0.05) continue;
    quotes.set(item.f12, { change, time });
  }
  if (quotes.size !== holdings.length || holdings.some((item) => !quotes.has(item.code))) {
    throw new Error("部分披露持仓缺少有效的当日行情");
  }

  const changePct = holdings.reduce(
    (sum, item) => sum + item.weight * quotes.get(item.code)!.change / 100,
    0
  );
  const nav = published.nav * (1 + changePct / 100);
  const time = holdings.reduce(
    (latest, item) => quotes.get(item.code)!.time > latest ? quotes.get(item.code)!.time : latest,
    ""
  );
  if (!Number.isFinite(nav) || nav <= 0 || !Number.isFinite(changePct) || !time) {
    throw new Error("披露持仓模型估值计算失败");
  }
  return {
    nav,
    change_pct: changePct,
    time,
    holdings_date: holdingsDate,
    coverage_pct: coveragePct,
    holdings_count: holdings.length,
    method,
  };
}
