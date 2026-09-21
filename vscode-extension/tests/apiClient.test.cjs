const assert = require("node:assert/strict");
const http = require("node:http");
const { once } = require("node:events");
const { test } = require("node:test");
const { ApiClientError, fetchEstimations } = require("../out/apiClient.js");

const valid = {
  code: "110011", estimated_nav: 1.02, estimated_change_pct: 2, base_nav: 1,
};

async function serve(t, handler) {
  const server = http.createServer(handler);
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  t.after(async () => {
    const closed = new Promise((resolve) => server.close(resolve));
    server.closeAllConnections();
    await closed;
  });
  return `http://127.0.0.1:${server.address().port}`;
}

function errorKind(kind, statusCode) {
  return (error) => {
    assert.ok(error instanceof ApiClientError);
    assert.equal(error.kind, kind);
    if (statusCode !== undefined) assert.equal(error.statusCode, statusCode);
    return true;
  };
}

test("nullable fields, empty lists and base path/trailing slash normalization", async (t) => {
  const paths = [];
  const base = await serve(t, (req, res) => {
    paths.push(req.url);
    assert.equal(req.headers.accept, "application/json");
    res.setHeader("Content-Type", "application/json");
    res.end(JSON.stringify([
      valid,
      { code: "000001", estimated_nav: null, estimated_change_pct: null, base_nav: null },
    ]));
  });
  for (const suffix of ["", "/", "///"]) {
    const items = await fetchEstimations(` ${base}${suffix} `);
    assert.equal(items.length, 2);
    assert.equal(items[1].estimated_nav, null);
  }
  await fetchEstimations(`${base}/proxy///?ignored=1#fragment`);
  assert.deepEqual(paths, ["/api/v1/funds", "/api/v1/funds", "/api/v1/funds", "/proxy/api/v1/funds"]);
  const emptyBase = await serve(t, (_req, res) => res.end("[]"));
  assert.deepEqual(await fetchEstimations(emptyBase), []);
});

for (const status of [301, 401, 404, 429, 500, 503]) {
  test(`HTTP ${status} is an HTTP error, not a JSON or success response`, async (t) => {
    const base = await serve(t, (_req, res) => {
      res.writeHead(status, { "Content-Type": "text/html", Location: "/do-not-follow" });
      res.end("<html>upstream debug information must not leak</html>");
    });
    await assert.rejects(fetchEstimations(base), errorKind("http", status));
  });
}

const invalidPayloads = [
  "<html>not JSON</html>", "", "null", "{}", '{"detail":"error"}',
  "[null]", "[1]", "[[]]", '[{"code":"110011"}]',
  JSON.stringify([{ ...valid, code: "１１００１１" }]),
  JSON.stringify([{ ...valid, code: "110011\n" }]),
  JSON.stringify([{ ...valid, estimated_nav: "1.02" }]),
  JSON.stringify([{ ...valid, base_nav: false }]),
  JSON.stringify([valid, valid]),
  '[{"code":"110011","estimated_nav":1e309,"estimated_change_pct":2,"base_nav":1}]',
];
for (const [index, body] of invalidPayloads.entries()) {
  test(`invalid JSON/shape ${index + 1} is rejected`, async (t) => {
    const base = await serve(t, (_req, res) => res.end(body));
    await assert.rejects(fetchEstimations(base), errorKind("payload"));
  });
}

test("204 has no usable fund payload", async (t) => {
  const base = await serve(t, (_req, res) => { res.writeHead(204); res.end(); });
  await assert.rejects(fetchEstimations(base), errorKind("payload"));
});

test("oversized responses are bounded", async (t) => {
  const base = await serve(t, (_req, res) => res.end(" ".repeat(1024 * 1024 + 1)));
  await assert.rejects(fetchEstimations(base), errorKind("payload"));
});

test("a stalled request hits the total timeout", async (t) => {
  const base = await serve(t, () => {});
  await assert.rejects(fetchEstimations(base, 60), errorKind("timeout"));
});

test("a slowly streaming response also hits the total timeout", async (t) => {
  const base = await serve(t, (_req, res) => {
    res.writeHead(200);
    res.write("[");
    const timer = setInterval(() => res.write(" "), 10);
    res.on("close", () => clearInterval(timer));
  });
  await assert.rejects(fetchEstimations(base, 80), errorKind("timeout"));
});

test("socket failure and truncated responses are transport errors", async (t) => {
  const disconnected = await serve(t, (req) => req.socket.destroy());
  await assert.rejects(fetchEstimations(disconnected), errorKind("transport"));
  const truncated = await serve(t, (_req, res) => {
    res.writeHead(200, { "Content-Length": "1000" });
    res.flushHeaders();
    res.write("[");
    setImmediate(() => res.destroy());
  });
  await assert.rejects(fetchEstimations(truncated), errorKind("transport"));
});

test("invalid URLs, credential-bearing URLs and deadlines fail before networking", async () => {
  for (const url of ["", "not-a-url", "ftp://localhost", "http://user:secret@localhost"]) {
    await assert.rejects(fetchEstimations(url), errorKind("configuration"));
  }
  for (const timeout of [0, -1, Infinity, NaN, 2147483648]) {
    await assert.rejects(fetchEstimations("http://127.0.0.1", timeout), errorKind("configuration"));
  }
});