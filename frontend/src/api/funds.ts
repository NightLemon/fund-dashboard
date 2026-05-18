/**
 * Pure-frontend API: tracked-fund list lives in localStorage,
 * live estimations come from Eastmoney JSONP.
 */
import {
  getTrackedFunds,
  addTrackedFund,
  removeTrackedFund,
} from "../storage/localStorage";
import {
  fetchFundEstimation,
  fetchFundEstimations,
  searchFundsRemote,
} from "./eastmoney";
import type { FundView, FundSearchResult } from "./types";

function parseNum(s: string | undefined): number | null {
  if (s === undefined || s === null || s === "") return null;
  const n = Number(s);
  return Number.isFinite(n) ? n : null;
}

export async function getFunds(): Promise<FundView[]> {
  const tracked = getTrackedFunds();
  if (tracked.length === 0) return [];
  const estimations = await fetchFundEstimations(tracked.map((t) => t.code));
  return tracked.map((t) => {
    const est = estimations[t.code];
    return {
      code: t.code,
      name: t.name || est?.name || t.code,
      fund_type: t.fund_type,
      base_nav: parseNum(est?.dwjz),
      base_nav_date: est?.jzrq ?? null,
      estimated_nav: parseNum(est?.gsz),
      estimated_change_pct: parseNum(est?.gszzl),
      updated_at: est?.gztime ?? null,
    };
  });
}

export async function getFund(code: string): Promise<FundView | null> {
  const tracked = getTrackedFunds().find((t) => t.code === code);
  const est = await fetchFundEstimation(code);
  if (!tracked && !est) return null;
  return {
    code,
    name: tracked?.name || est?.name || code,
    fund_type: tracked?.fund_type ?? null,
    base_nav: parseNum(est?.dwjz),
    base_nav_date: est?.jzrq ?? null,
    estimated_nav: parseNum(est?.gsz),
    estimated_change_pct: parseNum(est?.gszzl),
    updated_at: est?.gztime ?? null,
  };
}

export async function addFund(code: string): Promise<void> {
  // Look up name via search; fall back to code-only entry.
  const results = await searchFundsRemote(code);
  const hit = results.find((r) => r.code === code) ?? results[0];
  addTrackedFund({
    code,
    name: hit?.name ?? code,
    fund_type: hit?.fund_type ?? null,
  });
}

export async function removeFund(code: string): Promise<void> {
  removeTrackedFund(code);
}

export async function searchFunds(q: string): Promise<FundSearchResult[]> {
  return searchFundsRemote(q);
}
