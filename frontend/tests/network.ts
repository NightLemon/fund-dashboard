import { vi } from "vitest";

/** Emulate actual synchronous execution of a JSONP script, including currentScript. */
export function reply(script: HTMLScriptElement, data?: unknown, fixedName = "jsonpgz"): void {
  const params = new URL(script.src).searchParams;
  const callback = params.get("callback") ?? params.get("cb") ?? fixedName;
  const current = vi.spyOn(document, "currentScript", "get").mockReturnValue(script);
  try {
    const handler = (window as unknown as Record<string, unknown>)[callback];
    if (typeof handler === "function") handler(data);
  } finally {
    current.mockRestore();
  }
}

export function mockNetwork(respond: (script: HTMLScriptElement) => void): HTMLScriptElement[] {
  const scripts: HTMLScriptElement[] = [];
  const append = document.head.appendChild.bind(document.head);
  vi.spyOn(document.head, "appendChild").mockImplementation(<T extends Node>(node: T): T => {
    const result = append(node);
    if (node instanceof HTMLScriptElement) {
      scripts.push(node);
      void Promise.resolve().then(() => respond(node));
    }
    return result;
  });
  return scripts;
}

export const historyPayload = {
  ErrCode: 0,
  Data: { LSJZList: [
    { FSRQ: "2026-09-09", DWJZ: "4.1192", LJJZ: "5.9092", JZZZL: "-0.63" },
    { FSRQ: "2026-09-08", DWJZ: "4.1453", JZZZL: "0.50" },
  ] },
};

export const trackingIndexMetadata = {
  ErrCode: 0,
  Datas: {
    FCODE: "005918",
    INDEXCODE: "000300",
    INDEXNAME: "沪深300指数",
    BENCH: "沪深300指数收益率*95%+银行活期存款利率(税后)*5%",
  },
};

export function trackingIndexQuote(overrides: Record<string, unknown> = {}) {
  return {
    rc: 0,
    data: {
      f57: "000300",
      f58: "沪深300",
      f43: 100500,
      f60: 100000,
      f170: 50,
      f86: Date.parse("2026-09-21T02:20:00Z") / 1000,
      ...overrides,
    },
  };
}

export const holdingsMetadata = {
  ErrCode: 0,
  Expansion: "2026-06-30",
  Datas: {
    fundStocks: [
      { GPDM: "002821", GPJC: "凯莱英", JZBL: "10", NEWTEXCH: "0" },
      { GPDM: "688506", GPJC: "百利天恒", JZBL: "15", NEWTEXCH: "1" },
      { GPDM: "600276", GPJC: "恒瑞医药", JZBL: "20", NEWTEXCH: "1" },
    ],
  },
};

export function holdingsQuote(overrides: Record<string, unknown> = {}) {
  return {
    rc: 0,
    data: {
      diff: [
        { f12: "002821", f14: "凯莱英", f2: 102, f18: 100, f3: 2, f124: Date.parse("2026-09-21T02:20:00Z") / 1000 },
        { f12: "688506", f14: "百利天恒", f2: 101, f18: 100, f3: 1, f124: Date.parse("2026-09-21T02:20:01Z") / 1000 },
        { f12: "600276", f14: "恒瑞医药", f2: 99.5, f18: 100, f3: -0.5, f124: Date.parse("2026-09-21T02:20:02Z") / 1000 },
      ],
      ...overrides,
    },
  };
}

export function estimationPayload(code = "110011") {
  return {
    fundcode: code, name: "易方达中小盘混合", jzrq: "2026-09-08", dwjz: "4.1453",
    gsz: "4.1192", gszzl: "-0.63", gztime: "2026-09-09 14:00",
  };
}

export function searchItem(code = "110011", overrides: Record<string, unknown> = {}) {
  return { CODE: code, NAME: `基金${code}`, FundBaseInfo: {
    FTYPE: "混合型", DWJZ: "4.1192", FSRQ: "2026-09-09", ...overrides,
  } };
}
