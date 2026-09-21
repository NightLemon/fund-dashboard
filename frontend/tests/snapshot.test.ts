import { beforeEach, describe, expect, it, vi } from "vitest";

const validSnapshot = (overrides: Record<string, unknown> = {}) => ({
  schema_version: 1,
  dataset_version: "2026-09-21T08:00:00Z",
  generated_at: "2026-09-21T08:00:00Z",
  source: "fund-intelligence-lab",
  funds: [{
    code: "110011", name: "测试基金", fund_type: "混合型",
    base_nav: 4.1192, base_nav_date: "2026-09-20", published_change_pct: -0.63,
    estimated_nav: null, estimated_change_pct: null, updated_at: null,
    data_source: "eastmoney-history", is_degraded: true, data_message: "非实时",
    as_of: "2026-09-21T08:00:00Z", quality_flags: ["published_nav"],
    provenance: { run_ids: [] },
  }],
  ...overrides,
});

function jsonResponse(payload: unknown, status = 200): Response {
  return { ok: status >= 200 && status < 300, status, json: async () => payload } as Response;
}

beforeEach(() => {
  vi.resetModules();
  vi.unstubAllGlobals();
  vi.useFakeTimers();
  vi.stubEnv("VITE_DATA_MODE", "snapshot");
  vi.stubEnv("BASE_URL", "/fund-dashboard/");
  vi.setSystemTime(new Date("2026-09-21T09:00:00Z"));
});

describe("versioned snapshot data mode", () => {
  it("reads, maps and caches a valid snapshot using Vite base path", async () => {
    const fetchMock = vi.fn(async () => jsonResponse(validSnapshot()));
    vi.stubGlobal("fetch", fetchMock);
    const { getFund, getFunds, searchFunds } = await import("../src/api/funds");
    const [fund] = await getFunds();
    expect(fund).toMatchObject({ code: "110011", data_source: "eastmoney-history", as_of: "2026-09-21T08:00:00Z" });
    expect(fund.provenance).toEqual({ run_ids: [] });
    await expect(getFund("110011")).resolves.toEqual(fund);
    await expect(searchFunds("测试")).resolves.toEqual([{ code: "110011", name: "测试基金", fund_type: "混合型" }]);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/fund-dashboard/data/fund-intelligence.snapshot.json");
  });

  it.each([
    ["unsupported schema", validSnapshot({ schema_version: 2 })],
    ["future generation time", validSnapshot({ generated_at: "2026-09-21T09:00:01Z" })],
    ["duplicate code", validSnapshot({ funds: [validSnapshot().funds[0], validSnapshot().funds[0]] })],
    ["invalid code", validSnapshot({ funds: [{ ...validSnapshot().funds[0], code: "ABC" }] })],
    ["infinite number", validSnapshot({ funds: [{ ...validSnapshot().funds[0], base_nav: Infinity }] })],
    ["source contradiction", validSnapshot({ funds: [{ ...validSnapshot().funds[0], estimated_nav: 4.2 }] })],
  ])("rejects %s", async (_case, payload) => {
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(payload)));
    const { getFunds } = await import("../src/api/funds");
    await expect(getFunds()).rejects.toThrow("快照数据无效");
  });

  it("does not access network or localStorage for snapshot mutations", async () => {
    const fetchMock = vi.fn();
    const write = vi.spyOn(Storage.prototype, "setItem");
    vi.stubGlobal("fetch", fetchMock);
    const { addFund, removeFund } = await import("../src/api/funds");
    await expect(addFund("bad")).rejects.toThrow("版本化只读快照模式");
    await expect(removeFund("110011")).rejects.toThrow("版本化只读快照模式");
    expect(fetchMock).not.toHaveBeenCalled();
    expect(write).not.toHaveBeenCalled();
  });

  it("does not expose personal portfolio or management navigation", async () => {
    // Ant Design schedules layout work while its modules initialize. This test
    // does not assert time, so real timers avoid deadlocking that initialization.
    vi.useRealTimers();
    vi.stubGlobal("fetch", vi.fn(async () => jsonResponse(validSnapshot())));
    const [React, { render, screen }, { MemoryRouter }] = await Promise.all([
      import("react"), import("@testing-library/react"), import("react-router-dom"),
    ]);
    const AppLayout = (await import("../src/components/layout/AppLayout")).default;
    render(React.createElement(MemoryRouter, null, React.createElement(AppLayout)));
    expect(screen.queryByText("持仓")).toBeNull();
    expect(screen.queryByText("管理")).toBeNull();
    expect(screen.getByText("看板")).toBeTruthy();
  }, 30_000);

  it("keeps direct mode on the existing storage and remote path", async () => {
    vi.stubEnv("VITE_DATA_MODE", "direct");
    localStorage.setItem("fund-dashboard:tracked-funds", "[]");
    const fetchMock = vi.fn();
    vi.stubGlobal("fetch", fetchMock);
    const { getFunds } = await import("../src/api/funds");
    await expect(getFunds()).resolves.toEqual([]);
    expect(fetchMock).not.toHaveBeenCalled();
  }, 30_000);
});
