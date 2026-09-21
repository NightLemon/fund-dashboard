import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Dashboard from "../src/components/dashboard/Dashboard";
import FundDetail from "../src/components/detail/FundDetail";

const privatePortfolio = JSON.stringify([
  { fund_code: "110011", shares: 987.65, avg_cost: 123.4567 },
]);

const snapshot = {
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
};

function snapshotResponse(): Response {
  return { ok: true, status: 200, json: async () => snapshot } as Response;
}

const queryClients = new Set<QueryClient>();

function queryClient(): QueryClient {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClients.add(client);
  return client;
}

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.stubEnv("VITE_DATA_MODE", "snapshot");
  vi.stubEnv("BASE_URL", "/fund-dashboard/");
  localStorage.setItem("fund-dashboard:portfolio", privatePortfolio);
  localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
    { code: "110011", name: "本地私密名称", fund_type: "混合型" },
  ]));
  vi.stubGlobal("fetch", vi.fn(async () => snapshotResponse()));
});

afterEach(() => {
  queryClients.forEach((client) => client.clear());
  queryClients.clear();
  vi.restoreAllMocks();
});

describe("snapshot portfolio privacy", () => {
  it("does not read or render local personal holdings on the dashboard", async () => {
    vi.useRealTimers();
    const read = vi.spyOn(Storage.prototype, "getItem");

    render(
      <QueryClientProvider client={queryClient()}>
        <MemoryRouter><Dashboard /></MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("测试基金")).toBeTruthy());
    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByText("本地私密名称")).toBeNull();
    expect(screen.queryByText(/987\.65份/)).toBeNull();
    expect(screen.queryByText(/123\.4567/)).toBeNull();
    expect(screen.queryByText(/持仓盈亏/)).toBeNull();
  }, 30_000);

  it("does not read or render local personal holdings on fund detail", async () => {
    vi.useRealTimers();
    const read = vi.spyOn(Storage.prototype, "getItem");

    render(
      <QueryClientProvider client={queryClient()}>
        <MemoryRouter initialEntries={["/fund/110011"]}>
          <Routes><Route path="/fund/:code" element={<FundDetail />} /></Routes>
        </MemoryRouter>
      </QueryClientProvider>,
    );

    await waitFor(() => expect(screen.getByText("测试基金")).toBeTruthy());
    expect(read).not.toHaveBeenCalled();
    expect(screen.queryByText("我的持仓")).toBeNull();
    expect(screen.queryByText("持有份额")).toBeNull();
    expect(screen.queryByText("平均成本")).toBeNull();
    expect(screen.queryByText("成本金额")).toBeNull();
    expect(screen.queryByText("参考市值")).toBeNull();
    expect(screen.queryByText(/987\.65/)).toBeNull();
    expect(screen.queryByText(/123\.4567/)).toBeNull();
  }, 30_000);
});
