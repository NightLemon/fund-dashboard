import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getPositions,
  upsertPosition,
  removePosition as removePositionLS,
  getTrackedFunds,
  type Position,
} from "../storage/localStorage";
import { useFunds } from "./useFunds";
import { buildPortfolioView } from "../api/portfolio";

export function usePortfolio() {
  const { data: funds } = useFunds();
  return useQuery({
    queryKey: ["portfolio", funds],
    queryFn: () => {
      const positions = getPositions();
      const tracked = getTrackedFunds();
      const nameMap = new Map(tracked.map((t) => [t.code, t.name]));
      return buildPortfolioView(positions, nameMap, funds ?? []);
    },
    refetchInterval: 30000,
  });
}

export function useAddPosition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: Position) => {
      upsertPosition(body);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolio"] }),
  });
}

export function useUpdatePosition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      fundCode,
      body,
    }: {
      fundCode: string;
      body: { shares: number; avg_cost: number };
    }) => {
      upsertPosition({ fund_code: fundCode, ...body });
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolio"] }),
  });
}

export function useRemovePosition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (fundCode: string) => {
      removePositionLS(fundCode);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolio"] }),
  });
}
