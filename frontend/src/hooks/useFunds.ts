import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { getFunds, getFund, addFund, removeFund, searchFunds } from "../api/funds";

export function useFunds() {
  return useQuery({
    queryKey: ["funds"],
    queryFn: getFunds,
    refetchInterval: 30000,
    staleTime: 15000,
  });
}

export function useFund(code: string | undefined) {
  return useQuery({
    queryKey: ["fund", code],
    queryFn: () => getFund(code!),
    enabled: !!code,
    refetchInterval: 30000,
    staleTime: 15000,
  });
}

export function useAddFund() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (code: string) => addFund(code),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["funds"] }),
  });
}

export function useRemoveFund() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (code: string) => removeFund(code),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["funds"] });
      qc.invalidateQueries({ queryKey: ["portfolio"] });
    },
  });
}

export function useSearchFunds(q: string) {
  const query = q.trim();
  return useQuery({
    queryKey: ["fund-search", query],
    queryFn: () => searchFunds(query),
    enabled: query.length >= 2,
    staleTime: 60000,
    retry: false,
  });
}
