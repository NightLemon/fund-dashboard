import * as vscode from "vscode";
import { getConfig } from "./config";
import { ApiClientError, fetchEstimations } from "./apiClient";

export class StatusBarManager {
  private items: Map<string, vscode.StatusBarItem> = new Map();
  private timer: ReturnType<typeof setInterval> | undefined;
  private generation = 0;
  private requestGeneration = 0;

  constructor(context: vscode.ExtensionContext) {
    context.subscriptions.push(this);
  }

  start() {
    this.stop();
    const config = getConfig();
    const trackedFunds = config.trackedFunds;

    if (trackedFunds.length === 0) {
      // Show a single hint item
      const item = vscode.window.createStatusBarItem(
        vscode.StatusBarAlignment.Left,
        -100
      );
      item.text = "$(graph-line) 基金估值: 未配置";
      item.tooltip = "请在设置中配置 fundNav.trackedFunds";
      item.show();
      this.items.set("__hint__", item);
      return;
    }

    // Create a status bar item for each fund
    for (let i = 0; i < trackedFunds.length; i++) {
      const code = trackedFunds[i];
      const item = vscode.window.createStatusBarItem(
        vscode.StatusBarAlignment.Left,
        -100 - i
      );
      item.text = `$(loading~spin) ${code}`;
      try {
        const uri = vscode.Uri.parse(config.dashboardUrl);
        if (uri.scheme === "http" || uri.scheme === "https") {
          item.command = {
            title: "Open Fund Dashboard",
            command: "vscode.open",
            arguments: [uri],
          };
        }
      } catch {
        // A malformed dashboard setting must not break estimation polling.
      }
      item.show();
      this.items.set(code, item);
    }

    // Start polling
    void this.refresh();
    this.timer = setInterval(
      () => void this.refresh(),
      config.refreshInterval * 1000
    );
  }

  stop() {
    ++this.generation;
    ++this.requestGeneration;
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = undefined;
    }
    for (const item of this.items.values()) {
      item.dispose();
    }
    this.items.clear();
  }

  dispose() {
    this.stop();
  }

  private async refresh() {
    const generation = this.generation;
    const requestGeneration = ++this.requestGeneration;
    const isCurrent = () => generation === this.generation && requestGeneration === this.requestGeneration;
    const config = getConfig();
    try {
      const estimations = await fetchEstimations(config.apiBaseUrl);
      if (!isCurrent()) return;
      const estMap = new Map(estimations.map((e) => [e.code, e]));

      for (const [code, item] of this.items.entries()) {
        if (code === "__hint__") continue;

        const est = estMap.get(code);
        if (!est || est.estimated_nav === null || est.estimated_change_pct === null) {
          item.text = `$(graph-line) ${code}: --`;
          item.tooltip = `${code}: 暂无数据`;
          item.color = undefined;
          continue;
        }

        const sign = est.estimated_change_pct >= 0 ? "+" : "";
        const arrow = est.estimated_change_pct >= 0 ? "$(arrow-up)" : "$(arrow-down)";
        item.text = `${arrow} ${code}: ${est.estimated_nav.toFixed(4)} (${sign}${est.estimated_change_pct.toFixed(2)}%)`;
        item.tooltip = `${code}\n估算净值: ${est.estimated_nav.toFixed(4)}\n涨跌: ${sign}${est.estimated_change_pct.toFixed(2)}%\n基准净值: ${est.base_nav?.toFixed(4) ?? "--"}`;
        item.color = est.estimated_change_pct >= 0
          ? new vscode.ThemeColor("charts.red")
          : new vscode.ThemeColor("charts.green");
      }
    } catch (error) {
      if (!isCurrent()) return;
      for (const [code, item] of this.items.entries()) {
        if (code === "__hint__") continue;
        item.text = `$(warning) ${code}: 离线`;
        item.tooltip = `${code}: ${error instanceof ApiClientError ? error.message : "无法获取估值"}`;
        item.color = new vscode.ThemeColor("editorWarning.foreground");
      }
    }
  }
}
