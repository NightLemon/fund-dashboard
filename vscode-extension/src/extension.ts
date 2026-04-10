import * as vscode from "vscode";
import { StatusBarManager } from "./statusBar";

let statusBarManager: StatusBarManager | undefined;

export function activate(context: vscode.ExtensionContext) {
  statusBarManager = new StatusBarManager(context);
  statusBarManager.start();

  // Re-initialize on config change
  context.subscriptions.push(
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (e.affectsConfiguration("fundNav")) {
        statusBarManager?.stop();
        statusBarManager = new StatusBarManager(context);
        statusBarManager.start();
      }
    })
  );
}

export function deactivate() {
  statusBarManager?.stop();
}
