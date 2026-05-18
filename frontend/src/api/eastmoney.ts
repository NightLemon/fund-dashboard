/**
 * Eastmoney public APIs accessed via JSONP from the browser.
 *
 *  - fundgz: real-time fund estimation (one fund per request)
 *  - fundsuggest: fund name/code search
 */
import { jsonp } from "./jsonp";

export interface EastmoneyEstimation {
  fundcode: string;
  name: string;
  jzrq: string;       // last published NAV date "YYYY-MM-DD"
  dwjz: string;       // last published NAV (string)
  gsz: string;        // estimated current NAV (string)
  gszzl: string;      // estimated change % (string)
  gztime: string;     // estimation timestamp "YYYY-MM-DD HH:mm"
}

export async function fetchFundEstimation(
  code: string
): Promise<EastmoneyEstimation | null> {
  // Cache-busting via rt param; fundgz wraps response in `jsonpgz(...)`.
  const url = `https://fundgz.1234567.com.cn/js/${code}.js?rt=${Date.now()}`;
  try {
    const data = await jsonp<EastmoneyEstimation>({
      url,
      globalName: "jsonpgz",
      timeoutMs: 8000,
    });
    if (!data || !data.fundcode) return null;
    return data;
  } catch {
    return null;
  }
}

export async function fetchFundEstimations(
  codes: string[]
): Promise<Record<string, EastmoneyEstimation>> {
  const results = await Promise.all(codes.map((c) => fetchFundEstimation(c)));
  const map: Record<string, EastmoneyEstimation> = {};
  results.forEach((r, i) => {
    if (r) map[codes[i]] = r;
  });
  return map;
}

export interface FundSuggestItem {
  code: string;
  name: string;
  fund_type: string | null;
}

interface FundSuggestRaw {
  Datas?: Array<{
    CODE: string;
    NAME: string;
    FundBaseInfo?: { FTYPE?: string };
    FTYPE?: string;
  }>;
}

export async function searchFundsRemote(
  query: string
): Promise<FundSuggestItem[]> {
  if (query.trim().length < 1) return [];
  const url = `https://fundsuggest.eastmoney.com/FundSearch/api/FundSearchAPI.ashx?m=1&key=${encodeURIComponent(query.trim())}`;
  try {
    const data = await jsonp<FundSuggestRaw>({
      url,
      callbackParam: "callback",
      timeoutMs: 8000,
    });
    return (data.Datas ?? []).map((d) => ({
      code: d.CODE,
      name: d.NAME,
      fund_type: d.FundBaseInfo?.FTYPE ?? d.FTYPE ?? null,
    }));
  } catch {
    return [];
  }
}
