/**
 * A-share fee + position P&L helpers (mirrors server/trading/fees.py).
 * 佣金万 2.5（最低 5 元）+ 印花税 0.05%（卖出）。
 */

export const COMMISSION_RATE = 0.00025;
export const COMMISSION_MIN = 5.0;
export const STAMP_TAX_SELL = 0.0005;
export const FEE_LABEL_ZH = "佣金万2.5（最低5元）+ 印花税0.05%（卖出）";

export function commissionForNotional(notional: number): number {
  const n = Math.abs(Number(notional) || 0);
  if (n <= 0) return 0;
  return Math.max(n * COMMISSION_RATE, COMMISSION_MIN);
}

export function buyCommission(buyPrice: number, quantity: number): number {
  return commissionForNotional(buyPrice * quantity);
}

export function dilutedCost(buyPrice: number, quantity: number): number {
  const qty = Number(quantity) || 0;
  if (qty <= 0) return Number(buyPrice) || 0;
  const bp = Number(buyPrice) || 0;
  return (bp * qty + buyCommission(bp, qty)) / qty;
}

export function sellFees(sellPrice: number, quantity: number) {
  const notional = sellPrice * quantity;
  const commission = commissionForNotional(notional);
  const stampTax = Math.abs(notional) * STAMP_TAX_SELL;
  return {
    commission,
    stampTax,
    total: commission + stampTax,
    notional,
  };
}

/** 保本卖出价：覆盖买入本金 + 买入佣金 + 卖出佣金/印花税 */
export function breakEvenSellPrice(buyPrice: number, quantity: number): number {
  const qty = Number(quantity) || 0;
  const bp = Number(buyPrice) || 0;
  if (qty <= 0) return bp;
  const costBasis = bp * qty + buyCommission(bp, qty);
  const pFloor = (costBasis + COMMISSION_MIN) / (qty * (1 - STAMP_TAX_SELL));
  const pProp = costBasis / (qty * (1 - COMMISSION_RATE - STAMP_TAX_SELL));
  if (pFloor * qty * COMMISSION_RATE <= COMMISSION_MIN + 1e-12) {
    return Math.round(pFloor * 10000) / 10000;
  }
  return Math.round(pProp * 10000) / 10000;
}

export type PositionPnlView = {
  buyPrice: number;
  dilutedCost: number;
  buyCommission: number;
  breakEvenSell: number;
  sellEstimate: { atPrice: number; commission: number; stampTax: number; total: number };
  grossPnl: number | null;
  netPnl: number | null;
  /** 毛正净负：涨了但实为亏损 */
  warnGrossNet: boolean;
};

export function positionPnlView(
  buyPrice: number,
  quantity: number,
  last: number | null | undefined,
): PositionPnlView {
  const bp = Number(buyPrice) || 0;
  const qty = Number(quantity) || 0;
  const diluted = dilutedCost(bp, qty);
  const be = breakEvenSellPrice(bp, qty);
  const ref = last != null && last > 0 ? Number(last) : be;
  const sell = sellFees(ref, qty);
  let grossPnl: number | null = null;
  let netPnl: number | null = null;
  let warnGrossNet = false;
  if (last != null && qty !== 0) {
    const lastF = Number(last);
    grossPnl = (lastF - bp) * qty;
    netPnl = (lastF - diluted) * qty;
    warnGrossNet = grossPnl > 0 && netPnl < 0;
    const sellAt = sellFees(lastF, qty);
    return {
      buyPrice: bp,
      dilutedCost: diluted,
      buyCommission: buyCommission(bp, qty),
      breakEvenSell: be,
      sellEstimate: {
        atPrice: lastF,
        commission: sellAt.commission,
        stampTax: sellAt.stampTax,
        total: sellAt.total,
      },
      grossPnl,
      netPnl,
      warnGrossNet,
    };
  }
  return {
    buyPrice: bp,
    dilutedCost: diluted,
    buyCommission: buyCommission(bp, qty),
    breakEvenSell: be,
    sellEstimate: {
      atPrice: ref,
      commission: sell.commission,
      stampTax: sell.stampTax,
      total: sell.total,
    },
    grossPnl,
    netPnl,
    warnGrossNet,
  };
}
