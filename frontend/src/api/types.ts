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

export interface FundView {
  code: string;
  name: string;
  fund_type: string | null;
  base_nav: number | null;
  base_nav_date: string | null;
  estimated_nav: number | null;
  estimated_change_pct: number | null;
  updated_at: string | null;
}

export interface PositionView {
  fund_code: string;
  fund_name: string;
  shares: number;
  avg_cost: number;
  cost_value: number;
  current_nav: number | null;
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
}

export interface FundSearchResult {
  code: string;
  name: string;
  fund_type: string | null;
}
