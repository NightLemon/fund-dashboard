import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import FundCard from "../src/components/dashboard/FundCard";
import FundDetail from "../src/components/detail/FundDetail";
import FundManager from "../src/components/manage/FundManager";
import Portfolio from "../src/components/portfolio/Portfolio";
import Dashboard from "../src/components/dashboard/Dashboard";
import { useFunds, useFund, useSearchFunds, useAddFund, useRemoveFund } from "../src/hooks/useFunds";
import { usePortfolio, useAddPosition, useUpdatePosition, useRemovePosition } from "../src/hooks/usePortfolio";
import { buildPortfolioView } from "../src/api/portfolio";
import { publishedFund } from "./fixtures";

vi.mock("../src/hooks/useFunds", () => ({
  useFunds: vi.fn(), useFund: vi.fn(), useSearchFunds: vi.fn(), useAddFund: vi.fn(), useRemoveFund: vi.fn(),
}));
vi.mock("../src/hooks/usePortfolio", () => ({
  usePortfolio: vi.fn(), useAddPosition: vi.fn(), useUpdatePosition: vi.fn(), useRemovePosition: vi.fn(),
}));

beforeEach(() => {
  vi.mocked(useFunds).mockReturnValue({ data: [publishedFund()], isLoading: false, error: null } as ReturnType<typeof useFunds>);
  vi.mocked(useFund).mockReturnValue({ data: publishedFund(), isLoading: false, error: null } as ReturnType<typeof useFund>);
  vi.mocked(useSearchFunds).mockReturnValue({ data: [], isLoading: false, error: null, refetch: vi.fn() } as unknown as ReturnType<typeof useSearchFunds>);
  vi.mocked(usePortfolio).mockReturnValue({ data: buildPortfolioView([], new Map(), []), isLoading: false, error: null } as ReturnType<typeof usePortfolio>);
  vi.mocked(useAddFund).mockReturnValue({ isPending: false, mutateAsync: vi.fn() } as unknown as ReturnType<typeof useAddFund>);
  vi.mocked(useRemoveFund).mockReturnValue({ isPending: false, mutateAsync: vi.fn() } as unknown as ReturnType<typeof useRemoveFund>);
  vi.mocked(useAddPosition).mockReturnValue({ isPending: false, mutateAsync: vi.fn() } as unknown as ReturnType<typeof useAddPosition>);
  vi.mocked(useUpdatePosition).mockReturnValue({ isPending: false, mutateAsync: vi.fn() } as unknown as ReturnType<typeof useUpdatePosition>);
  vi.mocked(useRemovePosition).mockReturnValue({ isPending: false, mutateAsync: vi.fn() } as unknown as ReturnType<typeof useRemovePosition>);
});

describe("transparent NAV presentation", () => {
  it("labels tracking-index output as a model rather than an official NAV", () => {
    const model = publishedFund({
      code: "005918", name: "天弘沪深300ETF联接C", fund_type: "指数型-股票",
      base_nav: 1.4235, base_nav_date: "2026-09-18", published_change_pct: 1.03,
      estimated_nav: 1.430261625, estimated_change_pct: 0.475,
      updated_at: "2026-09-21 10:20:00", data_source: "tracking-index", is_degraded: false,
      data_message: "模型估值，不是基金公司公布净值，仅供参考。",
    });
    render(<MemoryRouter><FundCard fund={model} /></MemoryRouter>);
    expect(screen.getByText("1.4303")).toBeTruthy();
    expect(screen.getByText(/估算涨跌：\+0.47%/)).toBeTruthy();
    expect(screen.getByText("跟踪指数模型估值，仅供参考")).toBeTruthy();
    expect(screen.getByText(/跟踪指数模型估值（非官方净值）/)).toBeTruthy();
    expect(screen.queryByText(/实时估值不可用/)).toBeNull();
  });

  it("labels disclosed-holdings output and its limitations", () => {
    const model = publishedFund({
      code: "003095", name: "中欧医疗健康混合A", fund_type: "混合型-偏股",
      base_nav: 1.9645, base_nav_date: "2026-09-18", published_change_pct: -0.2,
      estimated_nav: 1.96941125, estimated_change_pct: 0.25,
      updated_at: "2026-09-21 10:20:02", data_source: "holdings-model", is_degraded: false,
      data_message: "按 2026-06-30 披露持仓估算；实际持仓可能已变化，不是基金公司公布净值。",
    });
    vi.mocked(useFund).mockReturnValue({ data: model, isLoading: false, error: null } as ReturnType<typeof useFund>);
    render(<MemoryRouter initialEntries={["/fund/003095"]}>
      <Routes><Route path="/fund/:code" element={<FundDetail />} /></Routes>
    </MemoryRouter>);
    expect(screen.getByText("1.9694")).toBeTruthy();
    expect(screen.getByText("+0.25%")).toBeTruthy();
    expect(screen.getByText("公开持仓模型估值")).toBeTruthy();
    expect(screen.getByText(/实际持仓可能已变化/)).toBeTruthy();
    expect(screen.getByText(/公开持仓模型估值（非官方净值）/)).toBeTruthy();
    expect(screen.queryByText(/实时估值不可用，当前为已公布净值/)).toBeNull();
  });

  it("card labels published NAV/date/change/source, not an estimate", () => {
    render(<MemoryRouter><FundCard fund={publishedFund()} /></MemoryRouter>);
    expect(screen.getByText("4.1192")).toBeTruthy();
    expect(screen.getByText("已公布净值")).toBeTruthy();
    expect(screen.getByText(/净值日期：2026-09-09/)).toBeTruthy();
    expect(screen.getByText(/公布日涨跌：-0.63%/)).toBeTruthy();
    expect(screen.getByText(/实时估值不可用，当前为已公布净值/)).toBeTruthy();
    expect(screen.getByText(/东方财富历史净值/)).toBeTruthy();
    expect(screen.queryByText(/估算涨跌/)).toBeNull();
  });

  it("missing percentage is --, not a fabricated zero or bare percent sign", () => {
    render(<MemoryRouter><FundCard fund={publishedFund({ published_change_pct: null })} /></MemoryRouter>);
    expect(screen.getByText("公布日涨跌：--")).toBeTruthy();
    expect(screen.queryByText(/0\.00%/)).toBeNull();
  });

  it("detail keeps unavailable estimation separate from published NAV", () => {
    render(<MemoryRouter initialEntries={["/fund/110011"]}>
      <Routes><Route path="/fund/:code" element={<FundDetail />} /></Routes>
    </MemoryRouter>);
    expect(screen.getByText("不可用")).toBeTruthy();
    expect(screen.getByText("4.1192")).toBeTruthy();
    expect(screen.getByText("公布日涨跌")).toBeTruthy();
    expect(screen.getByText("(2026-09-09)")).toBeTruthy();
    expect(screen.getByText(/非实时估值/)).toBeTruthy();
  });

  it("missing position NAV renders unknown totals, never zero, with an explanation", () => {
    const data = buildPortfolioView([
      { fund_code: "110011", shares: 100, avg_cost: 4 },
      { fund_code: "000001", shares: 200, avg_cost: 2 },
    ], new Map(), [publishedFund()]);
    vi.mocked(usePortfolio).mockReturnValue({ data, isLoading: false, error: null } as ReturnType<typeof usePortfolio>);
    const { container } = render(<Portfolio />);
    expect(screen.getByText("持仓净值不完整")).toBeTruthy();
    expect(screen.getByText(/避免将部分市值与全部成本比较/)).toBeTruthy();
    expect(screen.getByText(/非实时市值/)).toBeTruthy();
    const values = Array.from(container.querySelectorAll(".ant-statistic-content-value"), (node) => node.textContent);
    expect(values).toEqual(["--", "800.00", "--", "--"]);
    expect(screen.getByText(/已公布净值 · 2026-09-09/)).toBeTruthy();
  });

  it("search error is distinct from no matches and offers retry", () => {
    const refetch = vi.fn();
    vi.mocked(useSearchFunds).mockReturnValue({ data: undefined, isLoading: false, error: new Error("网络异常"), refetch } as unknown as ReturnType<typeof useSearchFunds>);
    render(<FundManager />);
    fireEvent.change(screen.getByPlaceholderText("输入基金代码或名称搜索"), { target: { value: "110011" } });
    expect(screen.getByText("搜索失败")).toBeTruthy();
    expect(screen.getByText("网络异常")).toBeTruthy();
    expect(screen.queryByText(/未找到匹配基金/)).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: /重\s*试/ }));
    expect(refetch).toHaveBeenCalledOnce();
  });

  it("a successful empty search explicitly says no matches", () => {
    render(<FundManager />);
    fireEvent.change(screen.getByPlaceholderText("输入基金代码或名称搜索"), { target: { value: "000000" } });
    expect(screen.getByText("未找到匹配基金，请核对代码或名称")).toBeTruthy();
    expect(screen.queryByText("搜索失败")).toBeNull();
  });

  it("a broken tracked-fund store is not presented as an empty dashboard", () => {
    vi.mocked(useFunds).mockReturnValue({ data: undefined, isLoading: false, error: new Error("本地数据已损坏") } as ReturnType<typeof useFunds>);
    render(<Dashboard />);
    expect(screen.getByText("基金列表加载失败")).toBeTruthy();
    expect(screen.getByText("本地数据已损坏")).toBeTruthy();
    expect(screen.queryByText(/暂无追踪基金/)).toBeNull();
  });
});
