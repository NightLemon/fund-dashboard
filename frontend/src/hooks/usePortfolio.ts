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
import { isSnapshotDataMode } from "../api/snapshot";

export function usePortfolio() {
  const { data: funds } = useFunds();
  const snapshotMode = isSnapshotDataMode();
  return useQuery({
    queryKey: ["portfolio", snapshotMode, funds],
    queryFn: () => {
      if (snapshotMode) return buildPortfolioView([], new Map(), funds ?? []);
      const positions = getPositions();
      const tracked = getTrackedFunds();
      const nameMap = new Map(tracked.map((t) => [t.code, t.name]));
      return buildPortfolioView(positions, nameMap, funds ?? []);
    },
    // Published snapshots must never inspect browser-local portfolio data.
    enabled: !snapshotMode,
    refetchInterval: 30000,
  });
}

export function useAddPosition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (body: Position) => {
      if (isSnapshotDataMode()) throw new Error("版本化只读快照模式下不能修改持仓");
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
      if (isSnapshotDataMode()) throw new Error("版本化只读快照模式下不能修改持仓");
      upsertPosition({ fund_code: fundCode, ...body });
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolio"] }),
  });
}

export function useRemovePosition() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (fundCode: string) => {
      if (isSnapshotDataMode()) throw new Error("版本化只读快照模式下不能修改持仓");
      removePositionLS(fundCode);
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["portfolio"] }),
  });
}
