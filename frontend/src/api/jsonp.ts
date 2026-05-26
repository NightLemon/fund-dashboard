/**
 * Lightweight JSONP loader for CORS-blocked endpoints (Eastmoney APIs).
 * Injects a <script> tag, waits for the callback, and resolves with the value.
 *
 * Two modes supported:
 *  1. Custom callback param: server wraps response in `<callbackName>(...)`.
 *     Pass `callbackParam` to insert the generated name into the URL.
 *  2. Fixed callback name: the script defines a known global (e.g. `jsonpgz`
 *     for fundgz). Pass `globalName` so we intercept that global once.
 */

let counter = 0;

// Serialize requests that share a fixed global callback name (e.g. fundgz's
// `jsonpgz`): if two scripts both write window.jsonpgz, the second clobbers
// the first and one response never lands at the right handler.
const globalLocks = new Map<string, Promise<unknown>>();

interface JsonpOptions {
  url: string;
  callbackParam?: string;
  globalName?: string;
  timeoutMs?: number;
}

export function jsonp<T = unknown>(opts: JsonpOptions): Promise<T> {
  if (opts.globalName) {
    const name = opts.globalName;
    const prev = globalLocks.get(name) ?? Promise.resolve();
    const next = prev.catch(() => undefined).then(() => runJsonp<T>(opts));
    globalLocks.set(
      name,
      next.catch(() => undefined)
    );
    return next;
  }
  return runJsonp<T>(opts);
}

function runJsonp<T>(opts: JsonpOptions): Promise<T> {
  return new Promise((resolve, reject) => {
    const id = `__jsonp_cb_${Date.now()}_${counter++}`;
    const w = window as unknown as Record<string, unknown>;
    const script = document.createElement("script");
    let timer: number;

    const cleanup = () => {
      delete w[id];
      if (opts.globalName) delete w[opts.globalName];
      if (script.parentNode) script.parentNode.removeChild(script);
      window.clearTimeout(timer);
    };

    const handler = (data: T) => {
      cleanup();
      resolve(data);
    };

    if (opts.callbackParam) {
      w[id] = handler;
      const sep = opts.url.includes("?") ? "&" : "?";
      script.src = `${opts.url}${sep}${opts.callbackParam}=${id}`;
    } else if (opts.globalName) {
      w[opts.globalName] = handler;
      script.src = opts.url;
    } else {
      reject(new Error("jsonp: must provide callbackParam or globalName"));
      return;
    }

    script.onerror = () => {
      cleanup();
      reject(new Error(`jsonp failed: ${opts.url}`));
    };

    timer = window.setTimeout(() => {
      cleanup();
      reject(new Error(`jsonp timeout: ${opts.url}`));
    }, opts.timeoutMs ?? 10000);

    document.head.appendChild(script);
  });
}
