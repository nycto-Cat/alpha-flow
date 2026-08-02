import { useEffect, useMemo, useState } from "react";
import { Button } from "../../components/ui";

const USER_ACCOUNT_ID = "paper_user";

export type PredictionActionRow = {
  id?: string;
  symbol: string;
  name?: string | null;
  score?: number | null;
  direction?: string;
  side?: string;
  price_at_predict?: number | null;
  last?: number | null;
  predict_date?: string | null;
};

function rowIsLong(it: PredictionActionRow): boolean {
  const d = (it.direction || it.side || "long").toLowerCase();
  return d !== "short";
}

function directionLabel(it: PredictionActionRow): string {
  if (it.direction === "short" || it.side === "short") return "看空";
  return "看多";
}

function defaultPrice(it: PredictionActionRow): string {
  const p = it.price_at_predict ?? it.last;
  if (p == null || Number.isNaN(Number(p)) || Number(p) <= 0) return "";
  return Number(p).toFixed(2);
}

type ToastFn = (message: string, tone?: "ok" | "err") => void;

function PaperOrderModal({
  it,
  predictDate,
  open,
  onClose,
  onToast,
}: {
  it: PredictionActionRow;
  predictDate: string;
  open: boolean;
  onClose: () => void;
  onToast: ToastFn;
}) {
  const [quantity, setQuantity] = useState(100);
  const [price, setPrice] = useState("");
  const [cash, setCash] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [fieldError, setFieldError] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    setQuantity(100);
    setPrice(defaultPrice(it));
    setFieldError(null);
    void fetch(`/api/paper/account?account_id=${encodeURIComponent(USER_ACCOUNT_ID)}`)
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        return r.json();
      })
      .then((data) => setCash(typeof data.cash === "number" ? data.cash : Number(data.cash)))
      .catch(() => setCash(null));
  }, [open, it]);

  const priceNum = Number(price);
  const qtyNum = Number(quantity);
  const estimated = useMemo(() => {
    if (!Number.isFinite(priceNum) || !Number.isFinite(qtyNum) || priceNum <= 0 || qtyNum <= 0) {
      return null;
    }
    return priceNum * qtyNum;
  }, [priceNum, qtyNum]);

  const overCash = cash != null && estimated != null && estimated > cash;

  const validate = (): string | null => {
    if (!Number.isFinite(qtyNum) || qtyNum <= 0) return "购买数量须大于 0";
    if (Math.abs(qtyNum - Math.round(qtyNum)) > 1e-9) return "购买数量须为整数股";
    if (qtyNum % 100 !== 0) return "A股须按整手（100 股整数倍）买入";
    if (!Number.isFinite(priceNum) || priceNum <= 0) return "买入价须大于 0";
    return null;
  };

  const submit = async () => {
    const err = validate();
    if (err) {
      setFieldError(err);
      return;
    }
    setFieldError(null);
    setBusy(true);
    try {
      const note = `预测战绩 ${predictDate} 看多 score=${it.score ?? "—"}`;
      const res = await fetch("/api/paper/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          account_id: USER_ACCOUNT_ID,
          symbol: it.symbol,
          side: "buy",
          quantity: qtyNum,
          price: priceNum,
          note,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = data?.detail;
        const msg =
          typeof detail === "object" && detail?.message
            ? String(detail.message)
            : typeof detail === "string"
              ? detail
              : res.statusText;
        throw new Error(msg);
      }
      onToast(`已买入 ${it.symbol} ${qtyNum}股`, "ok");
      onClose();
    } catch (e) {
      onToast(e instanceof Error ? e.message : String(e), "err");
    } finally {
      setBusy(false);
    }
  };

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <div className="w-full max-w-md rounded-[8px] border border-line bg-panel p-4 shadow-lg">
        <h3 className="text-[15px] font-semibold text-ink">加入模拟盘</h3>
        <p className="mt-1 text-[12px] text-muted">将买入到「我的模拟盘」（paper_user）</p>

        <div className="mt-3 rounded-[6px] border border-line bg-elevated/40 px-3 py-2">
          <p className="font-num text-[13px] text-ink">
            {it.symbol} {it.name || ""}
          </p>
          <p className="mt-1 text-[11px] text-muted">
            {directionLabel(it)} · 分数 {it.score == null ? "—" : Number(it.score).toFixed(3)} · 预测日{" "}
            {predictDate}
          </p>
        </div>

        <div className="mt-4 space-y-3">
          <label className="block text-[12px] text-muted">
            购买数量（股）
            <input
              type="number"
              min={100}
              step={100}
              className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
              value={quantity}
              onChange={(e) => setQuantity(Number(e.target.value))}
            />
          </label>
          <label className="block text-[12px] text-muted">
            买入价
            <input
              type="number"
              min={0.01}
              step={0.01}
              className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
            />
          </label>
          <p className="text-[12px] text-muted">
            预估金额{" "}
            <span className={["font-num", overCash ? "text-down" : "text-ink"].join(" ")}>
              {estimated == null ? "—" : estimated.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}
            </span>
            {cash != null ? (
              <span className="ml-2 font-num">可用现金 {cash.toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</span>
            ) : null}
          </p>
          {overCash ? <p className="text-[12px] text-down">超出可用现金</p> : null}
          {fieldError ? <p className="text-[12px] text-down">{fieldError}</p> : null}
        </div>

        <div className="mt-4 flex flex-wrap gap-2">
          <Button variant="primary" size="sm" disabled={busy} onClick={() => void submit()}>
            {busy ? "提交中…" : "确认买入"}
          </Button>
          <Button variant="secondary" size="sm" disabled={busy} onClick={onClose}>
            取消
          </Button>
        </div>
      </div>
    </div>
  );
}

export function PredictionRowActions({
  it,
  predictDate,
  onToast,
}: {
  it: PredictionActionRow;
  predictDate: string;
  onToast: ToastFn;
}) {
  const [watchAdded, setWatchAdded] = useState(false);
  const [watchBusy, setWatchBusy] = useState(false);
  const [orderOpen, setOrderOpen] = useState(false);
  const isLong = rowIsLong(it);
  const dir = directionLabel(it);

  const addWatchlist = async () => {
    if (watchAdded || watchBusy) return;
    setWatchBusy(true);
    try {
      const notes = `来自预测战绩 ${predictDate} ${dir} score=${it.score ?? "—"}`;
      const res = await fetch("/api/memory/watchlist", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbol: it.symbol,
          name: it.name || undefined,
          notes,
        }),
      });
      if (!res.ok) {
        const raw = await res.text();
        let msg = raw;
        try {
          const data = JSON.parse(raw);
          msg = data.detail || data.message || raw;
        } catch {
          /* use raw */
        }
        throw new Error(typeof msg === "string" ? msg : "加自选失败");
      }
      setWatchAdded(true);
      onToast(`已加自选 ${it.symbol}`, "ok");
    } catch (e) {
      onToast(e instanceof Error ? e.message : String(e), "err");
    } finally {
      setWatchBusy(false);
    }
  };

  return (
    <>
      <div className="flex flex-wrap gap-1">
        <Button
          variant="secondary"
          size="sm"
          disabled={watchAdded || watchBusy}
          onClick={() => void addWatchlist()}
        >
          {watchAdded ? "已加自选" : "加自选"}
        </Button>
        <span title={!isLong ? "看空预测不支持买入（A股不可做空）" : undefined}>
          <Button
            variant="secondary"
            size="sm"
            disabled={!isLong}
            onClick={() => setOrderOpen(true)}
          >
            加入模拟盘
          </Button>
        </span>
      </div>
      <PaperOrderModal
        it={it}
        predictDate={predictDate}
        open={orderOpen}
        onClose={() => setOrderOpen(false)}
        onToast={onToast}
      />
    </>
  );
}

export function PredictionToast({
  message,
  tone,
  onDismiss,
}: {
  message: string;
  tone: "ok" | "err";
  onDismiss: () => void;
}) {
  return (
    <div
      className={[
        "fixed bottom-4 left-1/2 z-[60] max-w-md -translate-x-1/2 rounded-[8px] border px-4 py-2 text-[13px] shadow-lg",
        tone === "ok" ? "border-accent/40 bg-panel text-ink" : "border-down/40 bg-panel text-down",
      ].join(" ")}
      role="status"
    >
      <span>{message}</span>
      <button type="button" className="ml-3 text-[11px] text-muted hover:text-ink" onClick={onDismiss}>
        关闭
      </button>
    </div>
  );
}
