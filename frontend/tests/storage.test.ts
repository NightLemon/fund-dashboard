import { describe, expect, it, vi } from "vitest";
import {
  getPositions, getTrackedFunds, setPositions, setTrackedFunds,
  removePosition, removeTrackedFund, type TrackedFund,
} from "../src/storage/localStorage";

const fundsKey = "fund-dashboard:tracked-funds";
const portfolioKey = "fund-dashboard:portfolio";

describe("local storage validation", () => {
  it("distinguishes absent data from corrupt data without overwriting it", () => {
    expect(getTrackedFunds()).toEqual([]);
    localStorage.setItem("fund-dashboard:tracked-funds", "{broken");
    expect(() => getTrackedFunds()).toThrow("已损坏");
    expect(localStorage.getItem("fund-dashboard:tracked-funds")).toBe("{broken");
  });
  it.each([{}, null, [null], [{ fund_code: "110011", shares: "10", avg_cost: 1 }]])("rejects invalid persisted positions: %j", (value) => {
    localStorage.setItem("fund-dashboard:portfolio", JSON.stringify(value));
    expect(() => getPositions()).toThrow("无效");
  });
  it("validates shares and cost before saving", () => {
    expect(() => setPositions([{ fund_code: "110011", shares: NaN, avg_cost: 1 }])).toThrow("有效正数");
    expect(localStorage.getItem("fund-dashboard:portfolio")).toBeNull();
  });
  it("does not alter tracked funds when the portfolio cannot be read", () => {
    const funds = JSON.stringify([{ code: "110011", name: "基金", fund_type: null }]);
    localStorage.setItem("fund-dashboard:tracked-funds", funds);
    localStorage.setItem("fund-dashboard:portfolio", "{broken");
    expect(() => removeTrackedFund("110011")).toThrow();
    expect(localStorage.getItem("fund-dashboard:tracked-funds")).toBe(funds);
  });

  it("normalizes only missing legacy fund_type in memory, even when writes are denied", () => {
    const raw = '[\n {"code":"110011","name":"旧基金"},\n {"code":"000001","name":"新基金","fund_type":"混合型"},\n {"code":"000961","name":"未知类型","fund_type":null}\n]';
    localStorage.setItem(fundsKey, raw);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("denied", "SecurityError");
    });
    const expected = [
      { code: "110011", name: "旧基金", fund_type: null },
      { code: "000001", name: "新基金", fund_type: "混合型" },
      { code: "000961", name: "未知类型", fund_type: null },
    ];
    expect(getTrackedFunds()).toEqual(expected);
    expect(getTrackedFunds()).toEqual(expected);
    expect(localStorage.getItem(fundsKey)).toBe(raw);
    expect(write).not.toHaveBeenCalled();
  });

  it.each([0, 1, false, true, [], {}].map((fund_type) => ({ fund_type })))(
    "still rejects explicit invalid fund_type: $fund_type", ({ fund_type }) => {
      const raw = JSON.stringify([{ code: "110011", name: "基金", fund_type }]);
      localStorage.setItem(fundsKey, raw);
      const write = vi.spyOn(Storage.prototype, "setItem");
      expect(() => getTrackedFunds()).toThrow("无效");
      expect(localStorage.getItem(fundsKey)).toBe(raw);
      expect(write).not.toHaveBeenCalled();
    }
  );

  it.each([
    { value: null },
    { value: {} },
    { value: [null] },
    { value: [{ code: "11001", name: "基金" }] },
    { value: [{ code: "110011", name: " " }] },
    { value: [{ code: "110011", name: 123 }] },
    { value: [{ code: "110011", name: "旧基金" }, { code: "110011", name: "新基金", fund_type: null }] },
  ])("does not let legacy normalization hide invalid or duplicate records: $value", ({ value }) => {
    const raw = JSON.stringify(value);
    localStorage.setItem(fundsKey, raw);
    expect(() => getTrackedFunds()).toThrow("无效");
    expect(localStorage.getItem(fundsKey)).toBe(raw);
  });

  it("keeps the write validator strict instead of implicitly migrating new input", () => {
    const legacy = [{ code: "110011", name: "基金" }] as TrackedFund[];
    expect(() => setTrackedFunds(legacy)).toThrow("无法保存");
    expect(localStorage.getItem(fundsKey)).toBeNull();
  });
});

describe("protected tracked fund removal", () => {
  const fund = { code: "110011", name: "基金", fund_type: null };
  const other = { code: "000001", name: "另一基金", fund_type: "混合型" };

  it.each([true, false])("never deletes an existing position, even if the fund is already untracked: tracked=%s", (tracked) => {
    const funds = JSON.stringify(tracked ? [fund, other] : [other]);
    const portfolio = '[ {"fund_code":"110011","shares":100,"avg_cost":4} ]';
    localStorage.setItem(fundsKey, funds);
    localStorage.setItem(portfolioKey, portfolio);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });
    const remove = vi.spyOn(Storage.prototype, "removeItem");
    const clear = vi.spyOn(Storage.prototype, "clear");

    expect(() => removeTrackedFund(fund.code)).toThrow("请先到「持仓」页手动删除持仓");
    expect(localStorage.getItem(fundsKey)).toBe(funds);
    expect(localStorage.getItem(portfolioKey)).toBe(portfolio);
    expect(write).not.toHaveBeenCalled();
    expect(remove).not.toHaveBeenCalled();
    expect(clear).not.toHaveBeenCalled();
  });

  it("removes the fund with one write after explicit position deletion, even if a second write would fail", () => {
    localStorage.setItem(fundsKey, JSON.stringify([fund, other]));
    setPositions([
      { fund_code: fund.code, shares: 100, avg_cost: 4 },
      { fund_code: other.code, shares: 200, avg_cost: 2 },
    ]);
    removePosition(fund.code);
    const portfolio = localStorage.getItem(portfolioKey);
    const setItem = localStorage.setItem.bind(localStorage);
    let calls = 0;
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation((key, value) => {
      if (++calls === 2) throw new DOMException("full", "QuotaExceededError");
      setItem(key, value);
    });

    expect(removeTrackedFund(fund.code)).toEqual([other]);
    expect(getTrackedFunds()).toEqual([other]);
    expect(localStorage.getItem(portfolioKey)).toBe(portfolio);
    expect(write).toHaveBeenCalledExactlyOnceWith(fundsKey, JSON.stringify([other]));
  });

  it("leaves both raw values unchanged if the single list write fails", () => {
    const funds = JSON.stringify([fund, other]);
    const portfolio = '[ {"fund_code":"000001","shares":200,"avg_cost":2} ]';
    localStorage.setItem(fundsKey, funds);
    localStorage.setItem(portfolioKey, portfolio);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
      throw new DOMException("full", "QuotaExceededError");
    });

    expect(() => removeTrackedFund(fund.code)).toThrow("保存失败");
    expect(localStorage.getItem(fundsKey)).toBe(funds);
    expect(localStorage.getItem(portfolioKey)).toBe(portfolio);
    expect(getTrackedFunds()).toEqual([fund, other]);
    expect(write).toHaveBeenCalledTimes(1);
  });

  it("does not create a portfolio key when removing an unheld fund", () => {
    localStorage.setItem(fundsKey, JSON.stringify([fund]));
    const write = vi.spyOn(Storage.prototype, "setItem");
    expect(removeTrackedFund(fund.code)).toEqual([]);
    expect(localStorage.getItem(portfolioKey)).toBeNull();
    expect(write).toHaveBeenCalledExactlyOnceWith(fundsKey, "[]");
  });

  it.each([false, true])("does not overwrite another tab's portfolio update on removal or later reads: writeFails=%s", (writeFails) => {
    const funds = JSON.stringify([fund, other]);
    const newerPositions = [{ fund_code: other.code, shares: 999, avg_cost: 3 }];
    const newerPortfolio = JSON.stringify(newerPositions);
    localStorage.setItem(fundsKey, funds);
    localStorage.setItem(portfolioKey, "[]");
    const setItem = localStorage.setItem.bind(localStorage);
    const write = vi.spyOn(Storage.prototype, "setItem").mockImplementation((key, value) => {
      if (key === fundsKey) {
        // Simulate another tab writing after our portfolio read, before the list write.
        setItem(portfolioKey, newerPortfolio);
        if (writeFails) throw new DOMException("full", "QuotaExceededError");
      }
      setItem(key, value);
    });

    if (writeFails) expect(() => removeTrackedFund(fund.code)).toThrow("保存失败");
    else expect(removeTrackedFund(fund.code)).toEqual([other]);
    expect(getTrackedFunds()).toEqual(writeFails ? [fund, other] : [other]);
    expect(getPositions()).toEqual(newerPositions);
    expect(localStorage.getItem(portfolioKey)).toBe(newerPortfolio);
    expect(write).toHaveBeenCalledExactlyOnceWith(fundsKey, JSON.stringify([other]));
  });
});