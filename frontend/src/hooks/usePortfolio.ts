import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  getPositions,
  upsertPosition,
  removePosition as removePositionLS,
  getTrackedFunds,
  type Position,
} from "../storage/localStorage";
import { useFunds } from "./useFunds";
import type { PortfolioView, PositionView } from "../api/types";

function buildView(
  positions: Position[],
  fundNames: Map<string, string>,
  navs: Map<string, number | null>
): PortfolioView {
  const items: PositionView[] = positions.map((p) => {
    const cost_value = p.shares * p.avg_cost;
    const nav = navs.get(p.fund_code) ?? null;
    const current_value = nav !== null ? p.shares * nav : null;
    const profit_loss = current_value !== null ? current_value - cost_value : null;
    const profit_loss_pct =
      profit_loss !== null && cost_value > 0
        ? (profit_loss / cost_value) * 100
        : null;
    return {
      fund_code: p.fund_code,
      fund_name: fundNames.get(p.fund_code) ?? p.fund_code,
      shares: p.shares,
      avg_cost: p.avg_cost,
      cost_value,
      current_nav: nav,
      current_value,
      profit_loss,
      profit_loss_pct,
    };
  });
  const total_cost = items.reduce((s, x) => s + x.cost_value, 0);
  const haveAll = items.every((x) => x.current_value !== null);
  const total_value = haveAll
    ? items.reduce((s, x) => s + (x.current_value ?? 0), 0)
    : null;
  const total_profit_loss = total_value !== null ? total_value - total_cost : null;
  const total_profit_loss_pct =
    total_profit_loss !== null && total_cost > 0
      ? (total_profit_loss / total_cost) * 100
      : null;
  return {
    positions: items,
    total_cost,
    total_value,
    total_profit_loss,
    total_profit_loss_pct,
  };
}

export function usePortfolio() {
  const { data: funds } = useFunds();
  return useQuery({
    queryKey: ["portfolio", funds],
    queryFn: () => {
      const positions = getPositions();
      const tracked = getTrackedFunds();
      const nameMap = new Map(tracked.map((t) => [t.code, t.name]));
      (funds ?? []).forEach((f) => nameMap.set(f.code, f.name));
      const navMap = new Map<string, number | null>(
        (funds ?? []).map((f) => [f.code, f.estimated_nav])
      );
      return buildView(positions, nameMap, navMap);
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
