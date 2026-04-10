import { useQuery } from "@tanstack/react-query";
import {
  getEstimationDetail,
  getIntraday,
  getHoldings,
  getNAVHistory,
} from "../api/funds";

export function useEstimationDetail(code: string) {
  return useQuery({
    queryKey: ["estimation-detail", code],
    queryFn: () => getEstimationDetail(code),
    refetchInterval: 30000,
    enabled: !!code,
  });
}

export function useIntraday(code: string) {
  return useQuery({
    queryKey: ["intraday", code],
    queryFn: () => getIntraday(code),
    refetchInterval: 60000,
    enabled: !!code,
  });
}

export function useHoldings(code: string) {
  return useQuery({
    queryKey: ["holdings", code],
    queryFn: () => getHoldings(code),
    refetchInterval: 30000,
    enabled: !!code,
  });
}

export function useNAVHistory(code: string, days = 30) {
  return useQuery({
    queryKey: ["nav-history", code, days],
    queryFn: () => getNAVHistory(code, days),
    enabled: !!code,
  });
}
