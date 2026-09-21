/**
 * Typed localStorage layer for tracked funds and portfolio.
 * All data is stored as JSON under namespaced keys.
 */
import { isFundCode, isRecord } from "../api/validation";
import type { TrackedFund, Position } from "../api/types";
export type { TrackedFund, Position } from "../api/types";

const NS = "fund-dashboard:";

function validFund(value: unknown): value is TrackedFund {
  return isRecord(value) && isFundCode(value.code) &&
    typeof value.name === "string" && !!value.name.trim() &&
    (value.fund_type === null || typeof value.fund_type === "string");
}

function validPosition(value: unknown): value is Position {
  return isRecord(value) && isFundCode(value.fund_code) &&
    typeof value.shares === "number" && Number.isFinite(value.shares) && value.shares > 0 &&
    typeof value.avg_cost === "number" && Number.isFinite(value.avg_cost) && value.avg_cost > 0 &&
    Number.isFinite(value.shares * value.avg_cost);
}

function read(key: string): unknown {
  try {
    const raw = localStorage.getItem(NS + key);
    return raw === null ? [] : JSON.parse(raw);
  } catch {
    throw new Error("本地数据无法读取或已损坏，请检查浏览器存储；未覆盖原始数据");
  }
}

function write<T>(key: string, value: T): void {
  try {
    localStorage.setItem(NS + key, JSON.stringify(value));
  } catch {
    throw new Error("本地数据保存失败，请检查浏览器存储权限或可用空间");
  }
}

// --- Tracked funds ---

export function getTrackedFunds(): TrackedFund[] {
  const stored = read("tracked-funds");
  // Legacy records may omit fund_type. Normalize only in memory; keep writes strict.
  const funds = Array.isArray(stored) ? stored.map((fund: unknown) =>
    isRecord(fund) && !("fund_type" in fund) ? { ...fund, fund_type: null } : fund
  ) : stored;
  if (!Array.isArray(funds) || !funds.every(validFund) || new Set(funds.map((f) => f.code)).size !== funds.length) {
    throw new Error("本地基金列表包含无效或重复数据，请检查浏览器存储；未覆盖原始数据");
  }
  return funds;
}

export function setTrackedFunds(funds: TrackedFund[]): void {
  if (!funds.every(validFund) || new Set(funds.map((f) => f.code)).size !== funds.length) {
    throw new Error("基金代码或名称无效，无法保存");
  }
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
  if (getPositions().some((p) => p.fund_code === code)) {
    throw new Error("该基金仍有持仓，请先到「持仓」页手动删除持仓，再移除基金");
  }
  // Write one key only: never cascade-delete holdings or replay snapshots over
  // another tab's changes. The check is not a cross-tab transaction/lock.
  setTrackedFunds(updated);
  return updated;
}

// --- Portfolio ---

export function getPositions(): Position[] {
  const positions = read("portfolio");
  if (!Array.isArray(positions) || !positions.every(validPosition) || new Set(positions.map((p) => p.fund_code)).size !== positions.length) {
    throw new Error("本地持仓包含无效或重复数据，请检查浏览器存储；未覆盖原始数据");
  }
  return positions;
}

export function setPositions(positions: Position[]): void {
  if (!positions.every(validPosition) || new Set(positions.map((p) => p.fund_code)).size !== positions.length) {
    throw new Error("持仓代码必须有效，份额和成本必须为有效正数且不能重复");
  }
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
