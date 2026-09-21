/** JSONP callbacks are scoped to the executing script, never to arrival order. */
let counter = 0;
type Handler = (data: unknown) => void;
interface FixedCallback {
  handlers: WeakMap<HTMLScriptElement, Handler>;
  dispatch: Handler;
}
const fixedCallbacks = new Map<string, FixedCallback>();

interface JsonpOptions {
  url: string;
  callbackParam?: string;
  globalName?: string;
  timeoutMs?: number;
}

export function jsonp<T = unknown>(opts: JsonpOptions): Promise<T> {
  return new Promise((resolve, reject) => {
    if (Boolean(opts.callbackParam) === Boolean(opts.globalName)) {
      reject(new Error("JSONP 必须指定且只能指定一种回调方式"));
      return;
    }
    const id = `__jsonp_cb_${Date.now()}_${counter++}`;
    const w = window as unknown as Record<string, unknown>;
    const script = document.createElement("script");
    script.async = true;
    let timer: number | undefined;
    let settled = false;
    let fixed: FixedCallback | undefined;

    const cleanup = () => {
      window.clearTimeout(timer);
      script.onload = null;
      script.onerror = null;
      fixed?.handlers.delete(script);
      if (opts.callbackParam) delete w[id];
      script.remove();
    };
    const fail = (message: string) => {
      if (settled) return;
      settled = true;
      cleanup();
      reject(new Error(message));
    };
    const handler: Handler = (data) => {
      if (settled || document.currentScript !== script) return;
      settled = true;
      cleanup();
      resolve(data as T);
    };

    if (opts.callbackParam) {
      w[id] = handler;
      const url = new URL(opts.url, document.baseURI);
      url.searchParams.set(opts.callbackParam, id);
      script.src = url.href;
    } else if (opts.globalName) {
      fixed = fixedCallbacks.get(opts.globalName);
      if (!fixed) {
        const handlers = new WeakMap<HTMLScriptElement, Handler>();
        fixed = {
          handlers,
          dispatch: (data) => {
            const executing = document.currentScript;
            if (executing instanceof HTMLScriptElement) handlers.get(executing)?.(data);
          },
        };
        fixedCallbacks.set(opts.globalName, fixed);
      }
      // Keep the dispatcher installed: cleaned-up late scripts become no-ops,
      // even when the next request is for the SAME fund. No serial timeout queue.
      w[opts.globalName] = fixed.dispatch;
      fixed.handlers.set(script, handler);
      script.src = opts.url;
    }

    script.onerror = () => fail("JSONP 网络加载失败，请检查网络或稍后重试");
    script.onload = () => fail("JSONP 加载完成但未调用回调，接口可能返回了 HTML 或已失效");
    timer = window.setTimeout(
      () => fail("JSONP 请求超时，请稍后重试"),
      opts.timeoutMs ?? 5000
    );
    document.head.appendChild(script);
  });
}
