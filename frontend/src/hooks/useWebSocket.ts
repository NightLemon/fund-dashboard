import { useEffect, useRef, useCallback } from "react";
import { useQueryClient } from "@tanstack/react-query";
import type { WSMessage, FundWithEstimation } from "../api/types";

export function useWebSocket() {
  const wsRef = useRef<WebSocket | null>(null);
  const retryDelay = useRef(5000);
  const qc = useQueryClient();

  const connect = useCallback(() => {
    const protocol = window.location.protocol === "https:" ? "wss:" : "ws:";
    const ws = new WebSocket(`${protocol}//${window.location.host}/api/v1/ws`);

    ws.onopen = () => {
      retryDelay.current = 5000; // reset on successful connect
    };

    ws.onmessage = (event) => {
      try {
        const msg: WSMessage = JSON.parse(event.data);
        if (msg.type === "estimation_update") {
          // Update the funds query cache with new estimations
          qc.setQueryData<FundWithEstimation[]>(["funds"], (old) => {
            if (!old) return old;
            return old.map((fund) => {
              const update = msg.funds.find((f) => f.code === fund.code);
              if (!update) return fund;
              return {
                ...fund,
                base_nav: update.base_nav,
                estimated_nav: update.estimated_nav,
                estimated_change_pct: update.estimated_change_pct,
                disclosed_stock_weight: update.disclosed_stock_weight,
                is_index_fund: update.is_index_fund,
                tracking_index_name: update.tracking_index_name,
                updated_at: msg.timestamp,
              };
            });
          });
        }
      } catch {
        // ignore parse errors
      }
    };

    ws.onclose = () => {
      // Reconnect with exponential backoff (5s, 10s, 20s, capped at 60s)
      setTimeout(connect, retryDelay.current);
      retryDelay.current = Math.min(retryDelay.current * 2, 60000);
    };

    wsRef.current = ws;
  }, [qc]);

  useEffect(() => {
    connect();
    return () => wsRef.current?.close();
  }, [connect]);
}
