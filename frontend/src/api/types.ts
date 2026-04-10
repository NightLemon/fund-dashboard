export interface FundWithEstimation {
  code: string;
  name: string;
  fund_type: string | null;
  base_nav: number | null;
  estimated_nav: number | null;
  estimated_change_pct: number | null;
  disclosed_stock_weight: number | null;
  updated_at: string | null;
  is_index_fund: boolean;
  tracking_index_name: string | null;
}

export interface StockContribution {
  code: string;
  name: string;
  weight: number;
  change_pct: number;
  contribution: number;
}

export interface FundEstimationDetail {
  fund_code: string;
  fund_name: string;
  base_nav: number;
  estimated_nav: number;
  estimated_change_pct: number;
  disclosed_stock_weight: number;
  holdings_quarter: string;
  stock_contributions: StockContribution[];
  updated_at: string;
  is_index_fund: boolean;
  tracking_index_name: string | null;
}

export interface IntradayPoint {
  time: string;
  estimated_nav: number;
  estimated_change_pct: number;
}

export interface HoldingItem {
  stock_code: string;
  stock_name: string;
  weight_pct: number;
  current_price: number | null;
  change_pct: number | null;
  contribution: number | null;
}

export interface NAVHistoryItem {
  date: string;
  unit_nav: number;
  cumulative_nav: number | null;
  daily_change_pct: number | null;
}

export interface FundSearchResult {
  code: string;
  name: string;
  fund_type: string | null;
}

export interface SystemStatus {
  market_open: boolean;
  tracked_fund_count: number;
  last_price_refresh: string | null;
  unique_stocks_count: number;
}

export interface WSMessage {
  type: string;
  timestamp: string;
  market_open: boolean;
  funds: {
    code: string;
    base_nav: number;
    estimated_nav: number;
    estimated_change_pct: number;
    disclosed_stock_weight: number;
    is_index_fund: boolean;
    tracking_index_name: string | null;
  }[];
}
