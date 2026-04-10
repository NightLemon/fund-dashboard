import client from "./client";
import type {
  FundWithEstimation,
  FundEstimationDetail,
  FundSearchResult,
  HoldingItem,
  IntradayPoint,
  NAVHistoryItem,
} from "./types";

export async function getFunds(): Promise<FundWithEstimation[]> {
  const { data } = await client.get<FundWithEstimation[]>("/funds");
  return data;
}

export async function addFund(code: string): Promise<void> {
  await client.post("/funds", { code });
}

export async function removeFund(code: string): Promise<void> {
  await client.delete(`/funds/${code}`);
}

export async function searchFunds(q: string): Promise<FundSearchResult[]> {
  const { data } = await client.get<FundSearchResult[]>("/funds/search", {
    params: { q },
  });
  return data;
}

export async function getEstimationDetail(
  code: string
): Promise<FundEstimationDetail> {
  const { data } = await client.get<FundEstimationDetail>(
    `/estimation/${code}`
  );
  return data;
}

export async function getIntraday(code: string): Promise<IntradayPoint[]> {
  const { data } = await client.get<IntradayPoint[]>(
    `/estimation/${code}/intraday`
  );
  return data;
}

export async function getHoldings(code: string): Promise<HoldingItem[]> {
  const { data } = await client.get<HoldingItem[]>(`/funds/${code}/holdings`);
  return data;
}

export async function getNAVHistory(
  code: string,
  days = 30
): Promise<NAVHistoryItem[]> {
  const { data } = await client.get<NAVHistoryItem[]>(
    `/funds/${code}/nav-history`,
    { params: { days } }
  );
  return data;
}
