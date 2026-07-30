import { useMemo, useState } from "react";
import { Button } from "../../components/ui";
import type { CashCorrectionResult } from "./stateCorrectionTypes";

type Props = {
  accountId: string;
  currentCash: number;
  totalAssets: number;
  cumulativePnl: number;
  open: boolean;
  onClose: () => void;
  onSuccess: (result: CashCorrectionResult) => void;
};

function fmt(n: number | undefined | null): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

export function CashCorrectionModal({
  accountId,
  currentCash,
  totalAssets,
  cumulativePnl,
  open,
  onClose,
  onSuccess,
}: Props) {
  const [newCash, setNewCash] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [result, setResult] = useState<CashCorrectionResult | null>(null);

  const nc = parseFloat(newCash);
  const previewDiff = useMemo(() => {
    if (!Number.isFinite(nc) || nc < 0) return null;
    return nc - currentCash;
  }, [nc, currentCash]);

  if (!open) return null;

  async function submit() {
    setErr(null);
    if (!reason.trim()) {
      setErr("请填写修正理由");
      return;
    }
    if (!Number.isFinite(nc) || nc < 0) {
      setErr("请输入有效现金（≥0）");
      return;
    }
    setBusy(true);
    try {
      const q = `account_id=${encodeURIComponent(accountId)}`;
      const res = await fetch(`/api/simulation/account/correct_cash?${q}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          new_cash: nc,
          reason: reason.trim(),
          expected_cash: currentCash,
        }),
      });
      const data = (await res.json()) as CashCorrectionResult & { detail?: { message?: string } };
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

  const previewTotal = previewDiff != null ? totalAssets + previewDiff : null;
  const previewPnl = previewDiff != null ? cumulativePnl + previewDiff : null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 p-4">
      <div className="max-h-[90vh] w-full max-w-md overflow-y-auto rounded-[10px] border border-line bg-panel p-4 shadow-lg">
        <h3 className="text-[15px] font-medium text-ink">修正账户现金</h3>
        <p className="mt-1 text-[12px] text-muted">当前现金 {fmt(currentCash)}</p>
        {result ? (
          <div className="mt-3 space-y-2 text-[12px]">
            <p className="font-medium text-positive">修正已提交</p>
            <p>
              现金 {fmt(result.before?.cash)} → {fmt(result.after?.cash)} · 总资产{" "}
              {fmt(result.before?.total_assets)} → {fmt(result.after?.total_assets)}
            </p>
            <p>
              累计收益 {fmt(result.before?.cumulative_pnl)} → {fmt(result.after?.cumulative_pnl)}
            </p>
            <Button type="button" onClick={onClose}>
              关闭
            </Button>
          </div>
        ) : (
          <>
            <label className="mt-3 block text-[12px] text-muted">
              新现金余额
              <input
                className="mt-1 w-full rounded border border-line bg-bg px-2 py-1.5 font-num text-ink"
                value={newCash}
                onChange={(e) => setNewCash(e.target.value)}
                inputMode="decimal"
              />
            </label>
            {previewDiff != null ? (
              <>
                <p className="mt-1 text-[11px] text-muted">
                  现金变动 {previewDiff >= 0 ? "+" : ""}
                  {previewDiff.toFixed(2)} 元
                </p>
                <p className="mt-1 text-[11px] text-muted">
                  预估总资产 {fmt(totalAssets)} → {fmt(previewTotal)} · 累计收益 {fmt(cumulativePnl)} →{" "}
                  {fmt(previewPnl)}
                </p>
              </>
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
              适用于已平仓错账等无法通过改成本价修正的场景；成交记录保持不变。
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
