import * as vscode from "vscode";

export interface ExtensionConfig {
  apiBaseUrl: string;
  trackedFunds: string[];
  refreshInterval: number;
  dashboardUrl: string;
}

export function getConfig(): ExtensionConfig {
  const config = vscode.workspace.getConfiguration("fundNav");
  return {
    apiBaseUrl: config.get("apiBaseUrl", "http://localhost:8000"),
    trackedFunds: config.get("trackedFunds", []),
    refreshInterval: config.get("refreshIntervalSeconds", 30),
    dashboardUrl: config.get("dashboardUrl", "http://localhost:5173"),
  };
}
