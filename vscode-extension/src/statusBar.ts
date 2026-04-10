import * as vscode from "vscode";
import { getConfig } from "./config";
import { fetchEstimations } from "./apiClient";

interface FundEstimation {
  code: string;
  estimated_nav: number;
  estimated_change_pct: number;
  base_nav: number;
}

export class StatusBarManager {
  private items: Map<string, vscode.StatusBarItem> = new Map();
  private timer: ReturnType<typeof setInterval> | undefined;
  private context: vscode.ExtensionContext;

  constructor(context: vscode.ExtensionContext) {
    this.context = context;
  }

  start() {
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
      this.context.subscriptions.push(item);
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
      item.command = {
        title: "Open Fund Dashboard",
        command: "vscode.open",
        arguments: [vscode.Uri.parse(config.dashboardUrl)],
      };
      item.show();
      this.items.set(code, item);
      this.context.subscriptions.push(item);
    }

    // Start polling
    this.refresh();
    this.timer = setInterval(
      () => this.refresh(),
      config.refreshInterval * 1000
    );
  }

  stop() {
    if (this.timer) {
      clearInterval(this.timer);
      this.timer = undefined;
    }
    for (const item of this.items.values()) {
      item.dispose();
    }
    this.items.clear();
  }

  private async refresh() {
    const config = getConfig();
    try {
      const estimations = await fetchEstimations(config.apiBaseUrl);
      const estMap = new Map(estimations.map((e) => [e.code, e]));

      for (const [code, item] of this.items.entries()) {
        if (code === "__hint__") continue;

        const est = estMap.get(code);
        if (!est) {
          item.text = `$(graph-line) ${code}: --`;
          item.tooltip = `${code}: 暂无数据`;
          continue;
        }

        const sign = est.estimated_change_pct >= 0 ? "+" : "";
        const arrow = est.estimated_change_pct >= 0 ? "$(arrow-up)" : "$(arrow-down)";
        item.text = `${arrow} ${code}: ${est.estimated_nav.toFixed(4)} (${sign}${est.estimated_change_pct.toFixed(2)}%)`;
        item.tooltip = `${code}\n估算净值: ${est.estimated_nav.toFixed(4)}\n涨跌: ${sign}${est.estimated_change_pct.toFixed(2)}%\n基准净值: ${est.base_nav.toFixed(4)}`;
        item.color = est.estimated_change_pct >= 0
          ? new vscode.ThemeColor("charts.red")
          : new vscode.ThemeColor("charts.green");
      }
    } catch {
      for (const [code, item] of this.items.entries()) {
        if (code === "__hint__") continue;
        item.text = `$(warning) ${code}: 离线`;
        item.color = new vscode.ThemeColor("editorWarning.foreground");
      }
    }
  }
}
