export type StateCorrectionRow = {
  id: string;
  account_id: string;
  type: "position_cost" | "cash";
  symbol: string | null;
  old_value: number;
  new_value: number;
  diff: number;
  reason: string;
  operator: string;
  created_at?: string | null;
};

export type PositionCostCorrectionResult = {
  ok?: boolean;
  before?: {
    cost_price?: number;
    cost_amount?: number;
    cash?: number;
    position?: { gross_pnl?: number | null; net_pnl?: number | null };
  };
  after?: {
    cost_price?: number;
    cost_amount?: number;
    cash?: number;
    position?: { gross_pnl?: number | null; net_pnl?: number | null };
  };
  cash_diff?: number;
  account?: {
    cash?: number;
    total_assets?: number;
    cumulative_pnl?: number;
  };
  warnings?: string[];
};

export type CashCorrectionResult = {
  ok?: boolean;
  before?: { cash?: number; total_assets?: number; cumulative_pnl?: number };
  after?: { cash?: number; total_assets?: number; cumulative_pnl?: number };
  cash_diff?: number;
};
