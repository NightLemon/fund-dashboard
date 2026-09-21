export interface TrackedFund {
  code: string;
  name: string;
  fund_type: string | null;
}

export interface Position {
  fund_code: string;
  shares: number;
  avg_cost: number;
}

export type FundDataSource =
  | "fundgz"
  | "tracking-index"
  | "holdings-model"
  | "eastmoney-history"
  | "eastmoney-search"
  | "unavailable";

export const DATA_SOURCE_LABELS: Record<FundDataSource, string> = {
  fundgz: "天天基金估值（非官方净值）",
  "tracking-index": "跟踪指数模型估值（非官方净值）",
  "holdings-model": "公开持仓模型估值（非官方净值）",
  "eastmoney-history": "东方财富历史净值（基金已公布）",
  "eastmoney-search": "东方财富基金资料（基金已公布）",
  unavailable: "暂无可用数据",
};

export interface FundView {
  code: string;
  name: string;
  fund_type: string | null;
  base_nav: number | null;
  base_nav_date: string | null;
  published_change_pct: number | null;
  estimated_nav: number | null;
  estimated_change_pct: number | null;
  updated_at: string | null;
  data_source: FundDataSource;
  is_degraded: boolean;
  data_message: string | null;
  /** Present only for versioned, read-only snapshot datasets. */
  as_of?: string | null;
  quality_flags?: string[];
  provenance?: FundProvenance;
}

export interface FundProvenance {
  run_ids: string[];
}

export interface SnapshotMetadata {
  dataset_version: string;
  generated_at: string;
  source?: "fund-intelligence-lab";
}

export interface PositionView {
  fund_code: string;
  fund_name: string;
  shares: number;
  avg_cost: number;
  cost_value: number;
  current_nav: number | null;
  nav_source: FundDataSource;
  nav_date: string | null;
  is_estimated: boolean;
  data_message: string | null;
  current_value: number | null;
  profit_loss: number | null;
  profit_loss_pct: number | null;
}

export interface PortfolioView {
  positions: PositionView[];
  total_cost: number;
  total_value: number | null;
  total_profit_loss: number | null;
  total_profit_loss_pct: number | null;
  missing_nav_codes: string[];
  uses_published_nav: boolean;
}

export interface FundSearchResult {
  code: string;
  name: string;
  fund_type: string | null;
}
