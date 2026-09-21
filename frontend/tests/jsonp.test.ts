import { beforeEach, describe, expect, it, vi } from "vitest";
import { jsonp } from "../src/api/jsonp";
import { reply } from "./network";

function lastScript(): HTMLScriptElement {
  return document.head.querySelector("script:last-of-type")!;
}

describe("JSONP transport", () => {
  beforeEach(() => vi.useFakeTimers());

  it("rejects a network failure and cleans up", async () => {
    const pending = jsonp({ url: "https://example.test/110011.js", globalName: "jsonpgz" });
    const script = lastScript();
    script.dispatchEvent(new Event("error"));
    await expect(pending).rejects.toThrow("网络加载失败");
    expect(script.isConnected).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it("detects loaded HTML/no callback immediately instead of waiting for timeout", async () => {
    const pending = jsonp({ url: "https://example.test/110011.js", globalName: "jsonpgz", timeoutMs: 8000 });
    lastScript().dispatchEvent(new Event("load"));
    await expect(pending).rejects.toThrow("未调用回调");
    expect(vi.getTimerCount()).toBe(0);
  });

  it("resolves an empty jsonpgz() as empty so the data layer can reject it", async () => {
    const pending = jsonp({ url: "https://example.test/110011.js", globalName: "jsonpgz" });
    reply(lastScript());
    await expect(pending).resolves.toBeUndefined();
  });

  it("routes concurrent fixed callbacks by executing script, out of order", async () => {
    const first = jsonp({ url: "https://example.test/110011.js", globalName: "jsonpgz" });
    const firstScript = lastScript();
    const second = jsonp({ url: "https://example.test/000001.js", globalName: "jsonpgz" });
    const secondScript = lastScript();
    expect(document.head.querySelectorAll("script")).toHaveLength(2);
    reply(secondScript, { fundcode: "000001" });
    reply(firstScript, { fundcode: "110011" });
    await expect(first).resolves.toEqual({ fundcode: "110011" });
    await expect(second).resolves.toEqual({ fundcode: "000001" });
  });

  it.each(["000001", "110011"])("ignores late timed-out responses while %s is active", async (code) => {
    const old = jsonp({ url: "https://example.test/110011.js", globalName: "jsonpgz", timeoutMs: 100 });
    const oldScript = lastScript();
    const rejection = expect(old).rejects.toThrow("超时");
    await vi.advanceTimersByTimeAsync(100);
    await rejection;
    const fresh = jsonp({ url: `https://example.test/${code}.js`, globalName: "jsonpgz" });
    const freshScript = lastScript();
    const resolved = vi.fn();
    void fresh.then(resolved);
    reply(oldScript, { fundcode: "110011", gsz: "999" });
    // No currentScript is also untrusted, even if the code matches.
    (window as unknown as { jsonpgz: (data: unknown) => void }).jsonpgz({ fundcode: code });
    await Promise.resolve();
    expect(resolved).not.toHaveBeenCalled();
    expect(freshScript.isConnected).toBe(true);
    reply(freshScript, { fundcode: code, gsz: "4.1192" });
    await expect(fresh).resolves.toEqual({ fundcode: code, gsz: "4.1192" });
  });

  it("uses independent callback names and removes them after completion", async () => {
    const first = jsonp({ url: "https://example.test/search?key=a", callbackParam: "callback" });
    const a = lastScript();
    const second = jsonp({ url: "https://example.test/search?key=b", callbackParam: "callback" });
    const b = lastScript();
    const aName = new URL(a.src).searchParams.get("callback")!;
    const bName = new URL(b.src).searchParams.get("callback")!;
    expect(aName).not.toBe(bName);
    reply(b, { Datas: [] });
    reply(a, { Datas: [1] });
    await expect(first).resolves.toEqual({ Datas: [1] });
    await expect(second).resolves.toEqual({ Datas: [] });
    expect((window as unknown as Record<string, unknown>)[aName]).toBeUndefined();
    expect((window as unknown as Record<string, unknown>)[bName]).toBeUndefined();
  });
});