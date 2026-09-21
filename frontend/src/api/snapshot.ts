import type {
  FundDataSource,
  FundProvenance,
  FundView,
  SnapshotMetadata,
} from "./types";

const SNAPSHOT_FILE = "data/fund-intelligence.snapshot.json";
const EXPECTED_SOURCE = "fund-intelligence-lab";
const DATA_SOURCES: readonly FundDataSource[] = [
  "fundgz",
  "tracking-index",
  "holdings-model",
  "eastmoney-history",
  "eastmoney-search",
  "unavailable",
];

interface SnapshotDataset extends SnapshotMetadata {
  schema_version: 1;
  funds: FundView[];
}

let snapshotPromise: Promise<SnapshotDataset> | undefined;

function snapshotError(path: string, message: string): never {
  throw new Error(`快照数据无效（${path}）：${message}`);
}

function object(value: unknown, path: string): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    snapshotError(path, "必须是对象");
  }
  return value as Record<string, unknown>;
}

function exactKeys(value: Record<string, unknown>, path: string, keys: readonly string[]): void {
  const expected = new Set(keys);
  for (const key of Object.keys(value)) {
    if (!expected.has(key)) snapshotError(`${path}.${key}`, "不允许未知字段");
  }
  for (const key of keys) {
    if (!(key in value)) snapshotError(`${path}.${key}`, "缺少字段");
  }
}

function optionalExactKeys(value: Record<string, unknown>, path: string, keys: readonly string[]): void {
  const expected = new Set(keys);
  for (const key of Object.keys(value)) {
    if (!expected.has(key)) snapshotError(`${path}.${key}`, "不允许未知字段");
  }
}

function text(value: unknown, path: string, nullable = false): string | null {
  if (nullable && value === null) return null;
  if (typeof value !== "string" || !value.trim()) snapshotError(path, "必须是非空字符串");
  return value;
}

function finiteNumber(value: unknown, path: string, nullable = false): number | null {
  if (nullable && value === null) return null;
  if (typeof value !== "number" || !Number.isFinite(value)) snapshotError(path, "必须是有限数值");
  return value;
}

function nullableBoolean(value: unknown, path: string): boolean {
  if (typeof value !== "boolean") snapshotError(path, "必须是布尔值");
  return value;
}

function assertDate(value: string, path: string): void {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) snapshotError(path, "必须是 YYYY-MM-DD 日期");
  const [, year, month, day] = match;
  const date = new Date(Date.UTC(Number(year), Number(month) - 1, Number(day)));
  if (date.getUTCFullYear() !== Number(year) || date.getUTCMonth() !== Number(month) - 1 || date.getUTCDate() !== Number(day)) {
    snapshotError(path, "不是有效日期");
  }
  if (date.getTime() > Date.now() + 86_399_999) snapshotError(path, "不能晚于当前日期");
}

function assertTimestamp(value: string, path: string): void {
  if (!/^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,3})?)?(?:Z|[+-]\d{2}:\d{2})?$/.test(value)) {
    snapshotError(path, "必须是有效时间戳");
  }
  const time = Date.parse(value);
  if (!Number.isFinite(time)) snapshotError(path, "必须是有效时间戳");
  const [date] = value.split(/[T ]/, 1);
  assertDate(date, path);
  if (time > Date.now()) snapshotError(path, "不能晚于当前时间");
}

function stringList(value: unknown, path: string): string[] {
  if (!Array.isArray(value) || value.some((item) => typeof item !== "string" || !item.trim())) {
    snapshotError(path, "必须是非空字符串数组");
  }
  return value as string[];
}

function fundProvenance(value: unknown, path: string): FundProvenance {
  const record = object(value, path);
  exactKeys(record, path, ["run_ids"]);
  return { run_ids: stringList(record.run_ids, `${path}.run_ids`) };
}

function validateFund(value: unknown, index: number, knownCodes: Set<string>): FundView {
  const path = `funds[${index}]`;
  const record = object(value, path);
  exactKeys(record, path, [
    "code", "name", "fund_type", "base_nav", "base_nav_date", "published_change_pct",
    "estimated_nav", "estimated_change_pct", "updated_at", "data_source", "is_degraded",
    "data_message", "as_of", "quality_flags", "provenance",
  ]);
  const code = text(record.code, `${path}.code`)!;
  if (!/^\d{6}$/.test(code)) snapshotError(`${path}.code`, "必须是 6 位半角数字");
  if (knownCodes.has(code)) snapshotError(`${path}.code`, "基金代码重复");
  knownCodes.add(code);

  const name = text(record.name, `${path}.name`)!;
  const fundType = record.fund_type === null ? null : text(record.fund_type, `${path}.fund_type`)!;
  const baseNav = finiteNumber(record.base_nav, `${path}.base_nav`, true);
  const baseNavDate = record.base_nav_date === null ? null : text(record.base_nav_date, `${path}.base_nav_date`)!;
  if (baseNav !== null && baseNav <= 0) snapshotError(`${path}.base_nav`, "必须大于 0");
  if (baseNavDate !== null) assertDate(baseNavDate, `${path}.base_nav_date`);
  const publishedChange = finiteNumber(record.published_change_pct, `${path}.published_change_pct`, true);
  const estimatedNav = finiteNumber(record.estimated_nav, `${path}.estimated_nav`, true);
  const estimatedChange = finiteNumber(record.estimated_change_pct, `${path}.estimated_change_pct`, true);
  if (estimatedNav !== null && estimatedNav <= 0) snapshotError(`${path}.estimated_nav`, "必须大于 0");
  const updatedAt = record.updated_at === null ? null : text(record.updated_at, `${path}.updated_at`)!;
  if (updatedAt !== null) assertTimestamp(updatedAt, `${path}.updated_at`);
  if (typeof record.data_source !== "string" || !DATA_SOURCES.includes(record.data_source as FundDataSource)) {
    snapshotError(`${path}.data_source`, "不是受支持的数据来源");
  }
  const dataSource = record.data_source as FundDataSource;
  const isDegraded = nullableBoolean(record.is_degraded, `${path}.is_degraded`);
  const dataMessage = record.data_message === null ? null : text(record.data_message, `${path}.data_message`)!;
  const asOf = record.as_of === null ? null : text(record.as_of, `${path}.as_of`)!;
  if (asOf !== null) assertTimestamp(asOf, `${path}.as_of`);
  const qualityFlags = stringList(record.quality_flags, `${path}.quality_flags`);
  const provenance = fundProvenance(record.provenance, `${path}.provenance`);

  if (dataSource === "fundgz" && (isDegraded || estimatedNav === null || updatedAt === null)) {
    snapshotError(path, "fundgz 必须提供非降级估值和估值时间");
  }
  if ((dataSource === "tracking-index" || dataSource === "holdings-model") &&
      (isDegraded || baseNav === null || baseNavDate === null || estimatedNav === null || updatedAt === null)) {
    snapshotError(path, "模型估值必须提供基准净值、日期、估值和估值时间");
  }
  if ((dataSource === "eastmoney-history" || dataSource === "eastmoney-search") &&
      (!isDegraded || baseNav === null || baseNavDate === null || estimatedNav !== null || estimatedChange !== null || updatedAt !== null)) {
    snapshotError(path, "已公布净值来源不能携带实时估值");
  }
  if (dataSource === "unavailable" &&
      (!isDegraded || baseNav !== null || baseNavDate !== null || publishedChange !== null || estimatedNav !== null || estimatedChange !== null || updatedAt !== null)) {
    snapshotError(path, "不可用来源不能携带净值或估值");
  }

  return {
    code, name, fund_type: fundType, base_nav: baseNav, base_nav_date: baseNavDate,
    published_change_pct: publishedChange, estimated_nav: estimatedNav,
    estimated_change_pct: estimatedChange, updated_at: updatedAt, data_source: dataSource,
    is_degraded: isDegraded, data_message: dataMessage, as_of: asOf,
    quality_flags: qualityFlags, provenance,
  };
}

function validateSnapshot(value: unknown): SnapshotDataset {
  const record = object(value, "snapshot");
  optionalExactKeys(record, "snapshot", ["schema_version", "dataset_version", "generated_at", "funds", "source"]);
  for (const key of ["schema_version", "dataset_version", "generated_at", "funds"] as const) {
    if (!(key in record)) snapshotError(`snapshot.${key}`, "缺少字段");
  }
  if (record.schema_version !== 1) snapshotError("snapshot.schema_version", "仅支持版本 1");
  const datasetVersion = text(record.dataset_version, "snapshot.dataset_version")!;
  const generatedAt = text(record.generated_at, "snapshot.generated_at")!;
  assertTimestamp(generatedAt, "snapshot.generated_at");
  if ("source" in record && record.source !== EXPECTED_SOURCE) {
    snapshotError("snapshot.source", `如提供必须为 ${EXPECTED_SOURCE}`);
  }
  if (!Array.isArray(record.funds)) snapshotError("snapshot.funds", "必须是数组");
  const knownCodes = new Set<string>();
  const funds = record.funds.map((fund, index) => validateFund(fund, index, knownCodes));
  return {
    schema_version: 1,
    dataset_version: datasetVersion,
    generated_at: generatedAt,
    ...(record.source === EXPECTED_SOURCE ? { source: EXPECTED_SOURCE } : {}),
    funds,
  };
}

export function isSnapshotDataMode(): boolean {
  return import.meta.env.VITE_DATA_MODE === "snapshot";
}

export function snapshotUrl(): string {
  const base = import.meta.env.BASE_URL || "/";
  return `${base.endsWith("/") ? base : `${base}/`}${SNAPSHOT_FILE}`;
}

async function loadSnapshot(): Promise<SnapshotDataset> {
  const response = await fetch(snapshotUrl());
  if (!response.ok) throw new Error(`快照数据读取失败（HTTP ${response.status}）`);
  let payload: unknown;
  try {
    payload = await response.json();
  } catch {
    throw new Error("快照数据无效：不是 JSON");
  }
  return validateSnapshot(payload);
}

export function getSnapshot(): Promise<SnapshotDataset> {
  snapshotPromise ??= loadSnapshot();
  return snapshotPromise;
}

export async function getSnapshotMetadata(): Promise<SnapshotMetadata> {
  const { dataset_version, generated_at, source } = await getSnapshot();
  return { dataset_version, generated_at, ...(source ? { source } : {}) };
}

/** Test-only escape hatch for independent fetch and validation cases. */
export function __resetSnapshotCacheForTests(): void {
  snapshotPromise = undefined;
}
