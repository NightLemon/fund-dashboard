import * as vscode from "vscode";

export interface ExtensionConfig {
  apiBaseUrl: string;
  trackedFunds: string[];
  refreshInterval: number;
  dashboardUrl: string;
}

export function getConfig(): ExtensionConfig {
  const config = vscode.workspace.getConfiguration("fundNav");
  const rawFunds = config.get<unknown>("trackedFunds", []);
  const rawInterval = config.get<number>("refreshIntervalSeconds", 30);
  return {
    apiBaseUrl: config.get("apiBaseUrl", "http://localhost:8000"),
    trackedFunds: Array.isArray(rawFunds)
      ? [...new Set(rawFunds.filter((code): code is string =>
          typeof code === "string" && code.length === 6 && /^[0-9]{6}$/.test(code)))]
      : [],
    refreshInterval: Number.isFinite(rawInterval) ? Math.min(86400, Math.max(5, rawInterval)) : 30,
    dashboardUrl: config.get("dashboardUrl", "http://localhost:5173"),
  };
}
