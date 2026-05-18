import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// GitHub Pages serves at /<repo-name>/. Override with VITE_BASE if needed.
const base = process.env.VITE_BASE ?? "/fund-dashboard/";

export default defineConfig({
  plugins: [react()],
  base,
});
