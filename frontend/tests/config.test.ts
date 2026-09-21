// @vitest-environment node
import { afterEach, describe, expect, it, vi } from "vitest";
import { resolveConfig } from "vite";
import config from "../vite.config";

afterEach(() => vi.unstubAllEnvs());

describe("deployment base", () => {
  it("defaults to GitHub Pages and accepts a root-path build override", async () => {
    vi.stubEnv("VITE_BASE_PATH", undefined);
    vi.stubEnv("VITE_BASE", undefined);
    const pages = await (typeof config === "function" ? config({ command: "build", mode: "test" }) : config);
    expect((await resolveConfig({ ...pages, configFile: false }, "build")).base).toBe("/fund-dashboard/");
    vi.stubEnv("VITE_BASE_PATH", "/");
    const root = await (typeof config === "function" ? config({ command: "build", mode: "test" }) : config);
    expect((await resolveConfig({ ...root, configFile: false }, "build")).base).toBe("/");
  });
});