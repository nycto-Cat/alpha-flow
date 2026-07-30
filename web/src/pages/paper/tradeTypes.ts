export type Trade = {
  id: string;
  symbol: string;
  side: string;
  price: number;
  quantity: number;
  amount: number;
  commission: number;
  tax: number;
  fee_total?: number;
  trade_time?: string | null;
  trade_date?: string | null;
  card_id?: string | null;
  note?: string | null;
};

export type CorrectionRow = {
  id: string;
  trade_id: string;
  symbol: string;
  side: string;
  quantity: number;
  old_price: number;
  new_price: number;
  cash_diff: number;
  reason: string;
  operator: string;
  created_at?: string | null;
};
