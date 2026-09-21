import * as https from "https";
import * as http from "http";

export interface EstimationItem {
  code: string;
  estimated_nav: number | null;
  estimated_change_pct: number | null;
  base_nav: number | null;
}

export type ApiErrorKind = "configuration" | "http" | "payload" | "timeout" | "transport";

export class ApiClientError extends Error {
  constructor(
    public readonly kind: ApiErrorKind,
    message: string,
    public readonly statusCode?: number
  ) {
    super(message);
    this.name = "ApiClientError";
  }
}

function isNullableNumber(value: unknown): value is number | null {
  return value === null || (typeof value === "number" && Number.isFinite(value));
}

function parseEstimations(data: string): EstimationItem[] {
  let value: unknown;
  try {
    value = JSON.parse(data);
  } catch {
    throw new ApiClientError("payload", "后端返回的内容不是有效 JSON");
  }
  if (!Array.isArray(value)) {
    throw new ApiClientError("payload", "后端返回的基金列表结构无效");
  }
  const codes = new Set<string>();
  return value.map((entry: unknown) => {
    if (typeof entry !== "object" || entry === null || Array.isArray(entry)) {
      throw new ApiClientError("payload", "后端返回的基金数据结构无效");
    }
    const item = entry as Record<string, unknown>;
    if (
      typeof item.code !== "string" || !/^[0-9]{6}$/.test(item.code) || item.code.length !== 6 ||
      codes.has(item.code) ||
      !isNullableNumber(item.estimated_nav) ||
      !isNullableNumber(item.estimated_change_pct) ||
      !isNullableNumber(item.base_nav)
    ) {
      throw new ApiClientError("payload", "后端返回的基金代码或估值字段无效");
    }
    codes.add(item.code);
    return {
      code: item.code,
      estimated_nav: item.estimated_nav,
      estimated_change_pct: item.estimated_change_pct,
      base_nav: item.base_nav,
    };
  });
}

export async function fetchEstimations(
  baseUrl: string,
  timeoutMs = 5000
): Promise<EstimationItem[]> {
  let url: URL;
  try {
    url = new URL(baseUrl.trim());
    if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
      throw new Error("Unsupported API URL");
    }
    url.pathname = `${url.pathname.replace(/\/+$/, "")}/api/v1/funds`;
    url.search = "";
    url.hash = "";
  } catch {
    throw new ApiClientError("configuration", "后端地址必须是有效的 HTTP/HTTPS 地址（不含凭据）");
  }
  if (!Number.isFinite(timeoutMs) || timeoutMs <= 0 || timeoutMs > 2147483647) {
    throw new ApiClientError("configuration", "请求超时必须是有效的正数毫秒值");
  }

  return new Promise((resolve, reject) => {
    const client = url.protocol === "https:" ? https : http;
    let req: http.ClientRequest | undefined;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let settled = false;
    const fail = (error: ApiClientError) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      reject(error);
    };
    try {
      req = client.get(url, { headers: { Accept: "application/json" } }, (res) => {
        res.on("error", () => fail(new ApiClientError("transport", "读取后端响应失败")));
        res.on("aborted", () => fail(new ApiClientError("transport", "后端响应被中断")));
        res.on("close", () => {
          if (!res.complete) fail(new ApiClientError("transport", "后端响应不完整"));
        });
        const status = res.statusCode ?? 0;
        if (status < 200 || status >= 300) {
          fail(new ApiClientError("http", `后端请求失败（HTTP ${status}）`, status));
          res.destroy();
          return;
        }
        let data = "";
        let bytes = 0;
        res.setEncoding("utf8");
        res.on("data", (chunk: string) => {
          if (settled) return;
          bytes += Buffer.byteLength(chunk, "utf8");
          if (bytes > 1024 * 1024) {
            fail(new ApiClientError("payload", "后端响应超过大小限制"));
            res.destroy();
            return;
          }
          data += chunk;
        });
        res.on("end", () => {
          if (settled) return;
          try {
            const funds = parseEstimations(data);
            settled = true;
            clearTimeout(timer);
            resolve(funds);
          } catch (error) {
            fail(error instanceof ApiClientError ? error : new ApiClientError("payload", "后端响应无效"));
          }
        });
      });
      req.on("error", () => fail(new ApiClientError("transport", "无法连接后端服务")));
      // A total deadline covers DNS, connect and a slowly streamed response, not
      // merely idle socket time. Do not expose URLs/credentials in UI errors.
      timer = setTimeout(() => {
        fail(new ApiClientError("timeout", "后端请求超时"));
        req?.destroy();
      }, timeoutMs);
    } catch {
      fail(new ApiClientError("transport", "无法发起后端请求"));
      req?.destroy();
    }
  });
}
