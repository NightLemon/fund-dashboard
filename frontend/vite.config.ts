import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "VITE_");
  // Build-time setting: Pages by default; VITE_BASE remains a legacy alias.
  const configured = (env.VITE_BASE_PATH ?? env.VITE_BASE ?? "/fund-dashboard/").trim();
  const base = `/${configured.replace(/^\/+|\/+$/g, "")}/`.replace(/\/+/g, "/");
  return { plugins: [react()], base };
});
