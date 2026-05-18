/**
 * Typed localStorage layer for tracked funds and portfolio.
 * All data is stored as JSON under namespaced keys.
 */

const NS = "fund-dashboard:";

export interface TrackedFund {
  code: string;
  name: string;
  fund_type: string | null;
}

export interface Position {
  fund_code: string;
  shares: number;
  avg_cost: number;
}

function read<T>(key: string, fallback: T): T {
  try {
    const raw = localStorage.getItem(NS + key);
    if (!raw) return fallback;
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

function write<T>(key: string, value: T): void {
  localStorage.setItem(NS + key, JSON.stringify(value));
}

// --- Tracked funds ---

export function getTrackedFunds(): TrackedFund[] {
  return read<TrackedFund[]>("tracked-funds", []);
}

export function setTrackedFunds(funds: TrackedFund[]): void {
  write("tracked-funds", funds);
}

export function addTrackedFund(fund: TrackedFund): TrackedFund[] {
  const funds = getTrackedFunds();
  if (funds.some((f) => f.code === fund.code)) return funds;
  const updated = [...funds, fund];
  setTrackedFunds(updated);
  return updated;
}

export function removeTrackedFund(code: string): TrackedFund[] {
  const updated = getTrackedFunds().filter((f) => f.code !== code);
  setTrackedFunds(updated);
  // Also remove any position for this fund
  setPositions(getPositions().filter((p) => p.fund_code !== code));
  return updated;
}

// --- Portfolio ---

export function getPositions(): Position[] {
  return read<Position[]>("portfolio", []);
}

export function setPositions(positions: Position[]): void {
  write("portfolio", positions);
}

export function upsertPosition(pos: Position): Position[] {
  const positions = getPositions();
  const idx = positions.findIndex((p) => p.fund_code === pos.fund_code);
  let updated: Position[];
  if (idx >= 0) {
    updated = positions.slice();
    updated[idx] = pos;
  } else {
    updated = [...positions, pos];
  }
  setPositions(updated);
  return updated;
}

export function removePosition(fundCode: string): Position[] {
  const updated = getPositions().filter((p) => p.fund_code !== fundCode);
  setPositions(updated);
  return updated;
}
