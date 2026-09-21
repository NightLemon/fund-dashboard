const assert = require("node:assert/strict");
const Module = require("node:module");
const { test } = require("node:test");

let settings = {};
let created = [];
const vscode = {
  workspace: {
    getConfiguration: () => ({ get: (name, fallback) => Object.hasOwn(settings, name) ? settings[name] : fallback }),
  },
  StatusBarAlignment: { Left: 1 },
  ThemeColor: class ThemeColor { constructor(id) { this.id = id; } },
  Uri: { parse: (value) => ({ scheme: new URL(value).protocol.slice(0, -1), value }) },
  window: {
    createStatusBarItem: () => {
      const item = { disposed: false, shown: false, writes: 0, show() { this.shown = true; }, dispose() { this.disposed = true; } };
      for (const name of ["text", "tooltip", "color", "command"]) {
        Object.defineProperty(item, name, {
          get() { return this[`_${name}`]; },
          set(value) {
            assert.equal(this.disposed, false, "must not mutate a disposed status item");
            this.writes++;
            this[`_${name}`] = value;
          },
        });
      }
      created.push(item);
      return item;
    },
  },
};

// Mock only VS Code's host API during module loading. HTTP validation is tested
// independently against loopback servers; no extension-host/framework install.
const originalLoad = Module._load;
let StatusBarManager, getConfig;
try {
  Module._load = function (request, ...args) {
    return request === "vscode" ? vscode : originalLoad.call(this, request, ...args);
  };
  ({ StatusBarManager } = require("../out/statusBar.js"));
  ({ getConfig } = require("../out/config.js"));
} finally {
  Module._load = originalLoad;
}
const api = require("../out/apiClient.js");
const complete = { code: "110011", estimated_nav: 1.02, estimated_change_pct: 2, base_nav: 1 };
const flush = () => new Promise((resolve) => setImmediate(resolve));

function deferred() {
  let resolve, reject;
  const promise = new Promise((ok, bad) => { resolve = ok; reject = bad; });
  return { promise, resolve, reject };
}

function setup(t, fetch, overrides = {}) {
  settings = { trackedFunds: ["110011"], ...overrides };
  created = [];
  const originalFetch = api.fetchEstimations;
  api.fetchEstimations = fetch;
  const context = { subscriptions: [] };
  const manager = new StatusBarManager(context);
  t.after(() => {
    manager.dispose();
    api.fetchEstimations = originalFetch;
  });
  return { manager, context };
}

test("null/missing valuations and a null base NAV do not crash", async (t) => {
  const { manager } = setup(t, async () => [
    { ...complete, estimated_nav: null, estimated_change_pct: null, base_nav: null },
    { ...complete, code: "000001", base_nav: null },
  ], { trackedFunds: ["110011", "000001", "161725"] });
  manager.start();
  await flush();
  assert.match(created[0].text, /110011: --/);
  assert.equal(created[0].color, undefined);
  assert.match(created[1].text, /1\.0200/);
  assert.match(created[1].tooltip, /基准净值: --/);
  assert.match(created[2].tooltip, /暂无数据/);
});

test("missing data clears old color/tooltip and API errors replace stale details", async (t) => {
  let response = [complete];
  let failure;
  const { manager } = setup(t, async () => {
    if (failure) throw failure;
    return response;
  });
  manager.start();
  await flush();
  const item = created[0];
  assert.equal(item.color.id, "charts.red");
  response = [];
  await manager.refresh();
  assert.equal(item.color, undefined);
  assert.match(item.tooltip, /暂无数据/);
  assert.doesNotMatch(item.tooltip, /1\.0200/);
  failure = new api.ApiClientError("http", "后端请求失败（HTTP 503）", 503);
  await manager.refresh();
  assert.match(item.text, /离线/);
  assert.match(item.tooltip, /HTTP 503/);
  assert.equal(item.color.id, "editorWarning.foreground");
  failure = undefined;
  response = [{ ...complete, estimated_change_pct: -2 }];
  await manager.refresh();
  assert.match(item.text, /-2\.00%/);
  assert.equal(item.color.id, "charts.green");
  assert.doesNotMatch(item.tooltip, /HTTP 503/);
});

for (const rejectOld of [false, true]) {
  test(`restart ignores stale ${rejectOld ? "failure" : "success"} responses`, async (t) => {
    const old = deferred(), current = deferred();
    let requests = 0;
    const { manager } = setup(t, () => (++requests === 1 ? old.promise : current.promise));
    manager.start();
    const disposedItem = created[0];
    manager.stop();
    manager.start();
    current.resolve([complete]);
    await flush();
    const item = created[1];
    const text = item.text;
    const writes = disposedItem.writes;
    if (rejectOld) old.reject(new Error("old endpoint failed"));
    else old.resolve([{ ...complete, estimated_nav: 9 }]);
    await flush();
    assert.equal(item.text, text);
    assert.equal(disposedItem.disposed, true);
    assert.equal(disposedItem.writes, writes);
  });

  test(`overlapping polls ignore the older ${rejectOld ? "failure" : "success"}`, async (t) => {
    const old = deferred(), current = deferred();
    let requests = 0;
    const { manager } = setup(t, () => (++requests === 1 ? old.promise : current.promise));
    manager.start();
    const refreshed = manager.refresh();
    current.resolve([complete]);
    await refreshed;
    const text = created[0].text;
    if (rejectOld) old.reject(new Error("stale error"));
    else old.resolve([{ ...complete, estimated_nav: 9 }]);
    await flush();
    assert.equal(created[0].text, text);
  });
}

test("stop/dispose prevents pending requests from mutating disposed items", async (t) => {
  const pending = deferred();
  const { manager, context } = setup(t, () => pending.promise);
  manager.start();
  const item = created[0];
  const writes = item.writes;
  context.subscriptions.forEach((resource) => resource.dispose());
  pending.resolve([complete]);
  await flush();
  assert.equal(item.disposed, true);
  assert.equal(item.writes, writes);
  assert.equal(manager.timer, undefined);
});

test("repeated start and invalid config do not leak items/subscriptions or crash", async (t) => {
  const { manager, context } = setup(t, async () => [], {
    trackedFunds: ["110011", "110011", "１１００１１", null, "123"],
    refreshIntervalSeconds: -1,
    dashboardUrl: "not a valid URL",
  });
  assert.deepEqual(getConfig().trackedFunds, ["110011"]);
  assert.equal(getConfig().refreshInterval, 5);
  manager.start();
  await flush();
  assert.equal(created[0].command, undefined);
  manager.start();
  await flush();
  assert.equal(created[0].disposed, true);
  assert.equal(context.subscriptions.length, 1);
  settings.refreshIntervalSeconds = Infinity;
  assert.equal(getConfig().refreshInterval, 30);
  settings.refreshIntervalSeconds = 1e12;
  assert.equal(getConfig().refreshInterval, 86400);
  settings.trackedFunds = "invalid";
  manager.start();
  assert.equal(manager.timer, undefined);
  assert.match(created.at(-1).text, /未配置/);
});