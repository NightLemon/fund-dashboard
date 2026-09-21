import { beforeEach, describe, expect, it, vi } from "vitest";
import { createElement } from "react";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { message } from "antd";
import FundManager from "../src/components/manage/FundManager";
import { publishedFund } from "./fixtures";
import {
  estimationPayload, historyPayload, mockNetwork, reply, searchItem,
  holdingsMetadata, holdingsQuote, trackingIndexMetadata, trackingIndexQuote,
} from "./network";

beforeEach(() => {
  vi.unstubAllGlobals();
  vi.resetModules();
  vi.useFakeTimers();
  vi.setSystemTime(new Date("2026-09-09T08:00:00Z"));
  localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
    { code: "110011", name: "测试基金", fund_type: "混合型" },
  ]));
});

describe("fund quote integration with mocked JSONP scripts", () => {
  it("restores 005918 with a labelled tracking-index model after fundgz is gone", async () => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "005918", name: "天弘沪深300ETF联接C", fund_type: "指数型-股票" },
    ]));
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("FundMNDetailInformation")
        ? trackingIndexMetadata : trackingIndexQuote();
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    const { getFunds } = await import("../src/api/funds");
    const scripts = mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("/f10/lsjz")) reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.4235", JZZZL: "1.03" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      code: "005918",
      base_nav: 1.4235,
      base_nav_date: "2026-09-18",
      published_change_pct: 1.03,
      estimated_change_pct: 0.475,
      updated_at: "2026-09-21 10:20:00",
      data_source: "tracking-index",
      is_degraded: false,
    });
    expect(fund.estimated_nav).toBeCloseTo(1.430261625, 9);
    expect(fund.data_message).toContain("沪深300指数（000300）");
    expect(fund.data_message).toContain("基准权重 95.00%");
    expect(fund.data_message).toContain("不是基金公司公布净值");
    expect(scripts).toHaveLength(2);
    expect(fetchMock).toHaveBeenCalledTimes(2);
    const fetched = fetchMock.mock.calls.map(([input]) => new URL(String(input)));
    expect(fetched[0].searchParams.get("FCODE")).toBe("005918");
    expect(fetched[1].searchParams.get("secid")).toBe("1.000300");
  });

  it("uses an explicit fund-name mapping when the metadata API rejects a browser", async () => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "005918", name: "天弘沪深300ETF联接C", fund_type: "指数型-股票" },
    ]));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("FundMNDetailInformation")
        ? { Datas: null, ErrCode: 61136403 }
        : trackingIndexQuote();
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    }));
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("pingzhongdata")) script.dispatchEvent(new Event("error"));
      else reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.4235", JZZZL: "1.03" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      data_source: "tracking-index", is_degraded: false,
      estimated_change_pct: 0.475, updated_at: "2026-09-21 10:20:00",
    });
    expect(fund.data_message).toContain("跟踪标的由基金名称识别");
  });

  it("restores 003095 with a labelled disclosed-holdings model", async () => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "003095", name: "中欧医疗健康混合A", fund_type: "混合型-偏股" },
    ]));
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("FundMNDetailInformation")
        ? { Datas: null, ErrCode: 61136403 }
        : url.includes("FundMNInverstPosition") ? holdingsMetadata : holdingsQuote();
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("pingzhongdata")) script.dispatchEvent(new Event("error"));
      else reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.9645", JZZZL: "-0.20" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      code: "003095",
      base_nav: 1.9645,
      base_nav_date: "2026-09-18",
      published_change_pct: -0.2,
      updated_at: "2026-09-21 10:20:02",
      data_source: "holdings-model",
      is_degraded: false,
    });
    expect(fund.estimated_change_pct).toBeCloseTo(0.25, 9);
    expect(fund.estimated_nav).toBeCloseTo(1.96941125, 9);
    expect(fund.data_message).toContain("2026-06-30 披露的前 3 大股票实际权重");
    expect(fund.data_message).toContain("覆盖基金净值 45.00%");
    expect(fund.data_message).toContain("未披露资产按 0 涨跌计算");
    expect(fund.data_message).toContain("不是基金公司公布净值");
    expect(fetchMock).toHaveBeenCalledTimes(3);
    expect(new URL(String(fetchMock.mock.calls[0][0])).searchParams.get("callback")).toBe("fundDashboardCallback");
    expect(new URL(String(fetchMock.mock.calls[1][0])).searchParams.get("callback")).toBe("fundDashboardCallback");
    const quoteUrl = new URL(String(fetchMock.mock.calls[2][0]));
    expect(quoteUrl.searchParams.get("secids")).toBe("0.002821,1.688506,1.600276");
  });

  it("uses the public profile equal-weight proxy when browser holdings metadata is blocked", async () => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "003095", name: "中欧医疗健康混合A", fund_type: "混合型-偏股" },
    ]));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("FundMNDetailInformation") || url.includes("FundMNInverstPosition")
        ? { Datas: null, ErrCode: 61136403 } : holdingsQuote();
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    }));
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("pingzhongdata")) {
        (window as unknown as Record<string, unknown>).stockCodesNew = ["0.002821", "1.688506", "1.600276"];
        (window as unknown as Record<string, unknown>).Data_assetAllocation = {
          categories: ["2026-06-30"],
          series: [{ name: "股票占净比", data: [45] }],
        };
        script.dispatchEvent(new Event("load"));
      } else reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.9645", JZZZL: "-0.20" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({ data_source: "holdings-model", is_degraded: false });
    expect(fund.estimated_change_pct).toBeCloseTo(0.375, 9);
    expect(fund.data_message).toContain("以等权代表披露的股票仓位 45.00%");
    expect(fund.data_message).toContain("未向浏览器提供实际个股权重");
  });

  it.each([
    ["stale holdings", { ...holdingsMetadata, Expansion: "2026-01-01" }, holdingsQuote()],
    ["missing quote", holdingsMetadata, holdingsQuote({ diff: holdingsQuote().data.diff.slice(0, 2) })],
  ])("does not publish a holdings model with %s", async (_case, metadata, quotes) => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "003095", name: "中欧医疗健康混合A", fund_type: "混合型-偏股" },
    ]));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      const payload = url.includes("FundMNDetailInformation")
        ? { Datas: null, ErrCode: 61136403 }
        : url.includes("FundMNInverstPosition") ? metadata : quotes;
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    }));
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("pingzhongdata")) script.dispatchEvent(new Event("error"));
      else reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.9645", JZZZL: "-0.20" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      data_source: "eastmoney-history", is_degraded: true,
      estimated_nav: null, estimated_change_pct: null, updated_at: null,
    });
    expect(fund.data_message).toContain("持仓模型不可用");
  });

  it.each([
    ["stale", { f86: Date.parse("2026-09-20T07:00:00Z") / 1000 }],
    ["future", { f86: Date.parse("2026-09-21T02:33:00Z") / 1000 }],
    ["wrong-code", { f57: "000001" }],
    ["inconsistent-change", { f170: 200 }],
  ])("does not publish a tracking-index model with a %s quote", async (_case, overrides) => {
    vi.setSystemTime(new Date("2026-09-21T02:30:00Z"));
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify([
      { code: "005918", name: "天弘沪深300ETF联接C", fund_type: "指数型-股票" },
    ]));
    vi.stubGlobal("fetch", vi.fn(async (input: RequestInfo | URL) => {
      const payload = String(input).includes("FundMNDetailInformation")
        ? trackingIndexMetadata : trackingIndexQuote(overrides);
      return { ok: true, status: 200, text: async () => JSON.stringify(payload) } as Response;
    }));
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) script.dispatchEvent(new Event("load"));
      else if (script.src.includes("/f10/lsjz")) reply(script, { ErrCode: 0, Data: { LSJZList: [
        { FSRQ: "2026-09-18", DWJZ: "1.4235", JZZZL: "1.03" },
      ] } });
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      data_source: "eastmoney-history", is_degraded: true,
      estimated_nav: null, estimated_change_pct: null, updated_at: null,
    });
    expect(fund.data_message).toContain("跟踪指数模型不可用");
  });

  it.each(["network", "html", "empty", "wrong-code", "invalid-nav", "stale", "future-minute", "future-second"])(
    "falls back transparently to published NAV after %s", async (failure) => {
      const { getFunds } = await import("../src/api/funds");
      const scripts = mockNetwork((script) => {
        if (script.src.includes("fundgz")) {
          if (failure === "network") script.dispatchEvent(new Event("error"));
          else if (failure === "html") script.dispatchEvent(new Event("load"));
          else if (failure === "empty") reply(script);
          else if (failure === "wrong-code") reply(script, estimationPayload("000001"));
          else if (failure === "invalid-nav") reply(script, { ...estimationPayload(), gsz: " " });
          else if (failure === "future-minute") reply(script, { ...estimationPayload(), gztime: "2026-09-09 16:01" });
          else if (failure === "future-second") reply(script, { ...estimationPayload(), gztime: "2026-09-09 16:00:01" });
          else reply(script, { ...estimationPayload(), gztime: "2026-09-08 15:00" });
        } else reply(script, historyPayload);
      });
      const [fund] = await getFunds();
      expect(fund).toMatchObject({
        code: "110011", base_nav: 4.1192, base_nav_date: "2026-09-09",
        published_change_pct: -0.63, data_source: "eastmoney-history", is_degraded: true,
        estimated_nav: null, estimated_change_pct: null, updated_at: null,
      });
      expect(fund.data_message).toContain("实时估值不可用");
      expect(fund.data_message).toContain("非实时估值");
      if (failure.startsWith("future")) expect(fund.data_message).toContain("有效估值或估值时间");
      expect(scripts).toHaveLength(2);
      expect(new URL(scripts[1].src).searchParams.get("fundCode")).toBe("110011");
    }
  );

  it.each(["-0.63", "0", "", " ", "--"])("keeps estimated and published fields separate for change %j", async (change) => {
    const { getFunds } = await import("../src/api/funds");
    const scripts = mockNetwork((script) => reply(script, { ...estimationPayload(), gszzl: change }));
    const [fund] = await getFunds();
    expect(fund.data_source).toBe("fundgz");
    expect(fund.is_degraded).toBe(false);
    expect(fund.estimated_nav).toBe(4.1192);
    expect(fund.base_nav).toBe(4.1453);
    expect(fund.published_change_pct).toBeNull();
    expect(fund.estimated_change_pct).toBe(change === "0" ? 0 : change === "-0.63" ? -0.63 : null);
    expect(scripts).toHaveLength(1);
  });

  it("uses exact-code FundBaseInfo NAV when history fails, not the first search hit", async () => {
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz") || script.src.includes("/f10/lsjz")) script.dispatchEvent(new Event("error"));
      else reply(script, { Datas: [searchItem("000001", { DWJZ: "999" }), searchItem("110011", { FSRQ: "2026-09-09 00:00:00" })] });
    });
    const [fund] = await getFunds();
    expect(fund).toMatchObject({
      base_nav: 4.1192, base_nav_date: "2026-09-09", data_source: "eastmoney-search",
      is_degraded: true, estimated_nav: null, estimated_change_pct: null,
      published_change_pct: null, updated_at: null,
    });
  });

  it.each([null, { ErrCode: 1, Data: { LSJZList: [] } }, { ErrCode: 0, Data: { LSJZList: [] } }])(
    "reports empty/bad history plus non-matching search as unavailable: %j", async (history) => {
      const { getFunds } = await import("../src/api/funds");
      mockNetwork((script) => {
        if (script.src.includes("fundgz")) reply(script);
        else if (script.src.includes("/f10/lsjz")) reply(script, history);
        else reply(script, { Datas: [searchItem("000001", { DWJZ: "999" })] });
      });
      const [fund] = await getFunds();
      expect(fund.data_source).toBe("unavailable");
      expect(fund.base_nav).toBeNull();
      expect(fund.data_message).toContain("精确搜索未返回");
    }
  );

  it.each([null, "", " ", "--", "0", "-1", "NaN"])("does not fabricate prices from invalid published NAV %j", async (nav) => {
    const { getFunds } = await import("../src/api/funds");
    mockNetwork((script) => {
      if (script.src.includes("fundgz")) reply(script);
      else if (script.src.includes("/f10/lsjz")) reply(script, { ErrCode: 0, Data: { LSJZList: [{ FSRQ: "2026-09-09", DWJZ: nav }] } });
      else reply(script, { Datas: [searchItem("110011", { DWJZ: nav })] });
    });
    const [fund] = await getFunds();
    expect(fund).toMatchObject({ base_nav: null, estimated_nav: null, data_source: "unavailable", is_degraded: true });
    expect(fund.data_message).toContain("已公布净值获取失败");
  });

  it("has one timeout for an unavailable endpoint, shares same-fund calls, then recovers", async () => {
    const codes = ["110011", "000001", "000961", "161725", "000198"];
    localStorage.setItem("fund-dashboard:tracked-funds", JSON.stringify(codes.map((code) => ({ code, name: code, fund_type: null }))));
    const { getFunds, getFund } = await import("../src/api/funds");
    let recovered = false;
    const scripts = mockNetwork((script) => {
      if (script.src.includes("fundgz")) {
        if (recovered) reply(script, estimationPayload(new URL(script.src).pathname.split("/").pop()!.slice(0, 6)));
        // Before recovery, simulate a hung endpoint.
      } else reply(script, historyPayload);
    });
    const list = getFunds();
    const detail = getFund("110011");
    expect(scripts.filter((s) => s.src.includes("fundgz"))).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(3500);
    const funds = await list;
    await expect(detail).resolves.toMatchObject({ data_source: "eastmoney-history" });
    expect(funds).toHaveLength(5);
    expect(funds.every((fund) => fund.is_degraded)).toBe(true);
    expect(scripts.filter((s) => s.src.includes("/f10/lsjz"))).toHaveLength(5);
    await getFunds();
    expect(scripts).toHaveLength(6); // 15-second quote reuse, no duplicate calls.
    await vi.advanceTimersByTimeAsync(16_000);
    await getFunds();
    expect(scripts.filter((s) => s.src.includes("fundgz"))).toHaveLength(1); // short circuit
    recovered = true;
    await vi.advanceTimersByTimeAsync(45_000);
    const restored = await getFunds();
    expect(restored.every((fund) => !fund.is_degraded && fund.data_source === "fundgz")).toBe(true);
    expect(scripts.filter((s) => s.src.includes("fundgz"))).toHaveLength(6);
  });

  it("does not disable estimation for other funds after empty data from one fund", async () => {
    const { fetchFundEstimation } = await import("../src/api/eastmoney");
    mockNetwork((script) => reply(script, script.src.includes("110011") ? undefined : estimationPayload("000001")));
    await expect(fetchFundEstimation("110011")).rejects.toThrow("空数据");
    await expect(fetchFundEstimation("000001")).resolves.toMatchObject({ code: "000001", nav: 4.1192 });
  });

  it("selects the newest valid published row and preserves missing change as null", async () => {
    const { fetchPublishedNav } = await import("../src/api/eastmoney");
    mockNetwork((script) => reply(script, { ErrCode: 0, Data: { LSJZList: [
      { DWJZ: "4", FSRQ: "2026-09-08", JZZZL: "0" },
      { DWJZ: "0", FSRQ: "2026-09-09" },
      { DWJZ: "4.1192", FSRQ: "2026-09-09", JZZZL: " " },
      { DWJZ: "999", FSRQ: "2026-09-10" },
    ] } }));
    await expect(fetchPublishedNav("110011")).resolves.toMatchObject({ nav: 4.1192, date: "2026-09-09", change_pct: null });
  });

  it("does not request remote data for an empty tracked list", async () => {
    const { getFunds } = await import("../src/api/funds");
    localStorage.clear();
    const scripts = mockNetwork(() => {});
    await expect(getFunds()).resolves.toEqual([]);
    expect(scripts).toHaveLength(0);
  });

  it("loads legacy funds in list and detail with a null type without rewriting storage", async () => {
    const raw = '[ {"code":"110011","name":"旧基金"} ]';
    localStorage.setItem("fund-dashboard:tracked-funds", raw);
    const { getFunds, getFund } = await import("../src/api/funds");
    const scripts = mockNetwork((script) => reply(script, estimationPayload()));
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });

    const [fund] = await getFunds();
    expect(fund).toMatchObject({ code: "110011", name: "旧基金", fund_type: null, data_source: "fundgz" });
    await expect(getFund("110011")).resolves.toEqual(fund);
    expect(localStorage.getItem("fund-dashboard:tracked-funds")).toBe(raw);
    expect(write).not.toHaveBeenCalled();
    expect(scripts).toHaveLength(1);
  });
});

describe("search and add", () => {
  it.each([null, {}, { Datas: null }, { Datas: [null] }, { Datas: [{ CODE: "wrong", NAME: "基金" }] }, { ErrCode: 1, Datas: [] }])(
    "rejects malformed search responses, not an empty result: %j", async (payload) => {
      const { searchFundsRemote } = await import("../src/api/eastmoney");
      mockNetwork((script) => reply(script, payload));
      await expect(searchFundsRemote("110011")).rejects.toThrow("搜索");
    }
  );

  it("distinguishes successful zero results from search failure in detail and add", async () => {
    const { getFund, addFund, searchFunds } = await import("../src/api/funds");
    localStorage.clear();
    let failed = false;
    mockNetwork((script) => failed ? script.dispatchEvent(new Event("error")) : reply(script, { Datas: [] }));
    await expect(searchFunds("no results")).resolves.toEqual([]);
    await expect(getFund("000000")).resolves.toBeNull();
    await expect(addFund("000000")).rejects.toThrow("未找到代码");
    failed = true;
    await expect(searchFunds("110011")).rejects.toThrow("搜索失败");
    await expect(getFund("110011")).rejects.toThrow("搜索失败");
    await expect(addFund("110011")).rejects.toThrow("搜索失败");
    expect(localStorage.getItem("fund-dashboard:tracked-funds")).toBeNull();
  });

  it("adds only an exact match and never uses results[0]", async () => {
    const { addFund } = await import("../src/api/funds");
    localStorage.clear();
    mockNetwork((script) => reply(script, { Datas: [searchItem("000001"), searchItem("110011")] }));
    await addFund("110011");
    expect(JSON.parse(localStorage.getItem("fund-dashboard:tracked-funds")!)).toEqual([
      { code: "110011", name: "基金110011", fund_type: "混合型" },
    ]);
    await expect(addFund("000961")).rejects.toThrow("未找到代码");
    expect(JSON.parse(localStorage.getItem("fund-dashboard:tracked-funds")!)).toHaveLength(1);
  });

  it.each(["11001", "1100111", "１１００１１", "١١٠٠١١", "110011 ", " 110011", "11001a", "", "110011\n", "110011\r", "110011\u2028"])(
    "rejects invalid code %j before making a request", async (code) => {
      const { addFund } = await import("../src/api/funds");
      const scripts = mockNetwork(() => {});
      await expect(addFund(code)).rejects.toThrow("6位半角数字");
      expect(scripts).toHaveLength(0);
    }
  );
});

describe("fund removal through the manager and real mutation hooks", () => {
  it.each([true, false])("explains the rule and only removes funds without holdings: held=%s", async (held) => {
    vi.useRealTimers();
    const fundsKey = "fund-dashboard:tracked-funds";
    const portfolioKey = "fund-dashboard:portfolio";
    const funds = localStorage.getItem(fundsKey);
    const portfolio = held ? '[ {"fund_code":"110011","shares":100,"avg_cost":4} ]' : "[]";
    localStorage.setItem(portfolioKey, portfolio);
    const write = vi.spyOn(Storage.prototype, "setItem");
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    // Seed a fresh quote so these tests exercise real removal, not the remote quote transport.
    client.setQueryData(["funds"], [publishedFund()]);
    const { unmount } = render(createElement(QueryClientProvider, { client }, createElement(FundManager)));
    try {
      fireEvent.click(screen.getByRole("button", { name: /移\s*除/ }));
      expect(screen.getByText("移除仅取消追踪，不会删除持仓；如有持仓，请先到「持仓」页手动删除。")).toBeTruthy();
      fireEvent.click(screen.getByRole("button", { name: "移除基金" }));

      if (held) {
        expect(await screen.findByText("该基金仍有持仓，请先到「持仓」页手动删除持仓，再移除基金")).toBeTruthy();
        expect(screen.getByText("110011 测试基金")).toBeTruthy();
        expect(screen.queryByText("已移除")).toBeNull();
        expect(localStorage.getItem(fundsKey)).toBe(funds);
        expect(write).not.toHaveBeenCalled();
      } else {
        expect(await screen.findByText("已移除")).toBeTruthy();
        expect(await screen.findByText("暂无追踪基金")).toBeTruthy();
        expect(localStorage.getItem(fundsKey)).toBe("[]");
        expect(write).toHaveBeenCalledExactlyOnceWith(fundsKey, "[]");
      }
      expect(localStorage.getItem(portfolioKey)).toBe(portfolio);
    } finally {
      unmount();
      client.clear();
      act(() => { message.destroy(); });
    }
  });
});
