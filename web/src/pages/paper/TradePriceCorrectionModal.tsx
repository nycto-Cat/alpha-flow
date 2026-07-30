import { useMemo, useRef, useState } from "react";
import { Button } from "../../components/ui";
import type { Trade } from "./tradeTypes";

type Props = {
  trade: Trade;
  closedPosition?: boolean;
  open: boolean;
  onClose: () => void;
  onSuccess: (result: CorrectionResult) => void;
};

export type CorrectionResult = {
  ok?: boolean;
  before?: { price?: number; cash?: number; position?: { cost?: number } | null };
  after?: { price?: number; cash?: number; position?: { cost?: number } | null };
  cash_diff_actual?: number;
  closed_position?: boolean;
  warnings?: string[];
};

function fmt(n: number | undefined | null): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

export function TradePriceCorrectionModal({ trade, closedPosition, open, onClose, onSuccess }: Props) {
  const [newPrice, setNewPrice] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<CorrectionResult | null>(null);
  const idempotencyKeyRef = useRef(crypto.randomUUID());

  const np = parseFloat(newPrice);
  const previewDiff = useMemo(() => {
    if (!Number.isFinite(np) || np <= 0) return null;
    const q = trade.quantity;
    let d = (trade.price - np) * q;
    if (trade.side === "sell") d = -d;
    return d;
  }, [np, trade.price, trade.quantity, trade.side]);

  const isAuto = Boolean(
    trade.card_id || (trade.note || "").includes("auto_trade") || (trade.note || "").includes("mechanical:"),
  );
  const [autoConfirm, setAutoConfirm] = useState(false);

  if (!open) return null;

  async function submit() {
    setErr(null);
    if (!reason.trim()) {
      setErr("请填写修正理由");
      return;
    }
    if (!Number.isFinite(np) || np <= 0) {
      setErr("请输入有效新价格");
      return;
    }
    if (isAuto && !autoConfirm) {
      setErr("自动/机械成交修正需勾选二次确认");
      return;
    }
    setBusy(true);
    try {
      const idempotencyKey = idempotencyKeyRef.current;
      const res = await fetch(`/api/simulation/trades/${trade.id}/correct_price`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          new_price: np,
          reason: reason.trim(),
          idempotency_key: idempotencyKey,
        }),
      });
      const data = (await res.json()) as CorrectionResult & { detail?: { message?: string } };
      if (!res.ok) {
        const msg =
          typeof data.detail === "object" && data.detail?.message
            ? data.detail.message
            : JSON.stringify(data.detail || data);
        throw new Error(msg);
      }
      setResult(data);
      onSuccess(data);
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="max-h-[90vh] w-full max-w-md overflow-y-auto rounded-[10px] border border-line bg-panel p-4 shadow-lg">
        <h3 className="text-[15px] font-medium text-ink">修正成交价</h3>
        <p className="mt-1 text-[12px] text-muted">
          {trade.symbol} · {trade.side === "buy" ? "买入" : "卖出"} · {trade.quantity} 股 @ {fmt(trade.price)}
        </p>
        {result ? (
          <div className="mt-3 space-y-2 text-[12px]">
            <p className="font-medium text-positive">修正已提交</p>
            <p>
              价格 {fmt(result.before?.price)} → {fmt(result.after?.price)} · 现金{" "}
              {fmt(result.before?.cash)} → {fmt(result.after?.cash)}
            </p>
            {result.after?.position ? (
              <p>持仓成本 {fmt(result.before?.position?.cost)} → {fmt(result.after?.position?.cost)}</p>
            ) : null}
            <p>现金变动（实际） {fmt(result.cash_diff_actual)}</p>
            {(result.warnings || []).map((w) => (
              <p key={w} className="text-warn">
                {w}
              </p>
            ))}
            <Button type="button" onClick={onClose}>
              关闭
            </Button>
          </div>
        ) : (
          <>
            {closedPosition ? (
              <p className="mt-2 rounded border border-warn/50 bg-warn/15 p-2 text-[12px] font-medium text-warn">
                该交易已平仓，修正将改写历史盈亏与净值统计。
              </p>
            ) : null}
            {isAuto ? (
              <p className="mt-2 rounded border border-warn/40 bg-warn/10 p-2 text-[12px] text-warn">
                该笔来自自动/机械成交，修正需谨慎。
              </p>
            ) : null}
            <label className="mt-3 block text-[12px] text-muted">
              新成交价
              <input
                className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 font-num text-ink"
                value={newPrice}
                onChange={(e) => setNewPrice(e.target.value)}
                inputMode="decimal"
              />
            </label>
            {previewDiff != null ? (
              <p className="mt-1 text-[11px] text-muted">
                预估名义现金变动（不含佣金差） {previewDiff >= 0 ? "+" : ""}
                {previewDiff.toFixed(2)} 元
              </p>
            ) : null}
            <label className="mt-3 block text-[12px] text-muted">
              修正理由（必填）
              <textarea
                className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 text-ink"
                rows={3}
                value={reason}
                onChange={(e) => setReason(e.target.value)}
              />
            </label>
            {isAuto ? (
              <label className="mt-2 flex items-center gap-2 text-[12px]">
                <input type="checkbox" checked={autoConfirm} onChange={(e) => setAutoConfirm(e.target.checked)} />
                我确认要修正自动成交记录
              </label>
            ) : null}
            <p className="mt-2 text-[11px] text-muted">
              修正后账户现金与持仓成本将即时重算；历史 EOD 快照会标记 stale 并重算当日。
            </p>
            {err ? <p className="mt-2 text-[12px] text-negative">{err}</p> : null}
            <div className="mt-4 flex justify-end gap-2">
              <Button type="button" variant="ghost" onClick={onClose} disabled={busy}>
                取消
              </Button>
              <Button type="button" onClick={() => void submit()} disabled={busy}>
                {busy ? "提交中…" : "确认修正"}
              </Button>
            </div>
          </>
        )}
      </div>
    </div>
  );
}
