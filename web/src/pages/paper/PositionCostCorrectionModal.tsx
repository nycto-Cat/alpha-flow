import { useMemo, useState } from "react";
import { Button } from "../../components/ui";
import { positionPnlView } from "../../lib/tradingFees";
import type { PositionCostCorrectionResult } from "./stateCorrectionTypes";

type Position = {
  symbol: string;
  quantity: number;
  cost: number;
  last?: number | null;
};

type Props = {
  position: Position;
  accountId: string;
  open: boolean;
  onClose: () => void;
  onSuccess: (result: PositionCostCorrectionResult) => void;
};

function fmt(n: number | undefined | null): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

export function PositionCostCorrectionModal({ position, accountId, open, onClose, onSuccess }: Props) {
  const [newCost, setNewCost] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<PositionCostCorrectionResult | null>(null);

  const nc = parseFloat(newCost);
  const previewDiff = useMemo(() => {
    if (!Number.isFinite(nc) || nc <= 0) return null;
    return (position.cost - nc) * position.quantity;
  }, [nc, position.cost, position.quantity]);

  const pnlBefore = useMemo(
    () => positionPnlView(position.cost, position.quantity, position.last),
    [position.cost, position.quantity, position.last],
  );
  const pnlAfter = useMemo(() => {
    if (!Number.isFinite(nc) || nc <= 0) return null;
    return positionPnlView(nc, position.quantity, position.last);
  }, [nc, position.quantity, position.last]);

  if (!open) return null;

  async function submit() {
    setErr(null);
    if (!reason.trim()) {
      setErr("请填写修正理由");
      return;
    }
    if (!Number.isFinite(nc) || nc <= 0) {
      setErr("请输入有效新成本价");
      return;
    }
    setBusy(true);
    try {
      const q = `account_id=${encodeURIComponent(accountId)}`;
      const res = await fetch(`/api/simulation/positions/${position.symbol}/correct_cost?${q}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          new_cost_price: nc,
          reason: reason.trim(),
          expected_cost_price: position.cost,
        }),
      });
      const data = (await res.json()) as PositionCostCorrectionResult & {
        detail?: { message?: string };
      };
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
        <h3 className="text-[15px] font-medium text-ink">修正持仓成本</h3>
        <p className="mt-1 text-[12px] text-muted">
          {position.symbol} · {position.quantity} 股 · 当前成本 {fmt(position.cost)} · 成本金额{" "}
          {fmt(position.cost * position.quantity)}
        </p>
        {result ? (
          <div className="mt-3 space-y-2 text-[12px]">
            <p className="font-medium text-positive">修正已提交</p>
            <p>
              成本价 {fmt(result.before?.cost_price)} → {fmt(result.after?.cost_price)} · 现金{" "}
              {fmt(result.before?.cash)} → {fmt(result.after?.cash)}
            </p>
            <p>
              浮动盈亏（净） {fmt(result.before?.position?.net_pnl)} →{" "}
              {fmt(result.after?.position?.net_pnl)}
            </p>
            <p>现金变动 {fmt(result.cash_diff)}</p>
            <Button type="button" onClick={onClose}>
              关闭
            </Button>
          </div>
        ) : (
          <>
            <label className="mt-3 block text-[12px] text-muted">
              新成本价
              <input
                className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 font-num text-ink"
                value={newCost}
                onChange={(e) => setNewCost(e.target.value)}
                inputMode="decimal"
              />
            </label>
            {previewDiff != null ? (
              <p className="mt-1 text-[11px] text-muted">
                预估现金变动 {previewDiff >= 0 ? "+" : ""}
                {previewDiff.toFixed(2)} 元
              </p>
            ) : null}
            {pnlAfter ? (
              <p className="mt-1 text-[11px] text-muted">
                浮动盈亏（净） {fmt(pnlBefore.netPnl)} → {fmt(pnlAfter.netPnl)}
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
            <p className="mt-2 text-[11px] text-muted">
              不修改成交记录；仅调整当前持仓成本与现金。已平仓错账请用「修正现金」并在理由中说明。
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
