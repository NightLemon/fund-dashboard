export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isFundCode(value: unknown): value is string {
  // JavaScript's $ also matches before a final newline; length must be exact.
  return typeof value === "string" && value.length === 6 && /^[0-9]{6}$/.test(value);
}

export function requireFundCode(code: string): void {
  if (!isFundCode(code)) throw new Error("基金代码必须为6位半角数字");
}

export function parseNumber(value: unknown): number | null {
  if (typeof value !== "number" && typeof value !== "string") return null;
  if (typeof value === "string" && !/^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(value.trim())) {
    return null;
  }
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}

export function parseNav(value: unknown): number | null {
  const n = parseNumber(value);
  return n !== null && n > 0 ? n : null;
}

export function chinaToday(): string {
  return new Date(Date.now() + 8 * 60 * 60 * 1000).toISOString().slice(0, 10);
}

export function parseDate(value: unknown): string | null {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}(?:[ T]00:00:00)?$/.test(value)) return null;
  const text = value.slice(0, 10);
  const date = new Date(`${text}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === text && text <= chinaToday()
    ? text : null;
}

export function parseTimestamp(value: unknown): string | null {
  if (typeof value !== "string" ||
      !/^\d{4}-\d{2}-\d{2} (?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?$/.test(value)) return null;
  if (!parseDate(value.slice(0, 10))) return null;
  // Eastmoney timestamps are China time, regardless of the browser's timezone.
  const timestamp = Date.parse(`${value.replace(" ", "T")}+08:00`);
  return Number.isFinite(timestamp) && timestamp <= Date.now() ? value : null;
}

export function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : "请求失败，请稍后重试";
}