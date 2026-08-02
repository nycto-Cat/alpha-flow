/**
 * Selection case evidence-chain enrichment: factor attach + backtest linkage.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge, Banner, Button } from "../../components/ui";
import { fetchDefaultWindow, presetRange } from "../../lib/researchWindow";

type FactorBrief = {
  id: string;
  name?: string;
  status?: string;
  formula?: string | null;
  missing?: boolean;
};

type FactorSuggestion = {
  id: string | null;
  name: string;
  contribution?: number;
  value?: number;
  z?: number;
  direction?: "positive" | "negative";
  rank_by?: "contribution" | "z";
  trade_date?: string;
  source?: string;
};

type FactorSuggestionsPayload = {
  symbol?: string;
  trade_date?: string | null;
  reason?: string | null;
  by_contribution?: FactorSuggestion[];
  by_z?: FactorSuggestion[];
  overlap_ids?: string[];
};

type CaseDetail = {
  id: string;
  symbol: string;
  factor_ids?: string[];
  factors?: FactorBrief[];
  backtest_id?: string | null;
  backtest?: {
    id?: string;
    name?: string;
    start_date?: string;
    end_date?: string;
    missing?: boolean;
    metrics?: {
      annual_return?: number;
      sharpe?: number;
      excess_annual_return?: number | null;
    };
  } | null;
  completeness?: { layers?: Record<string, boolean> };
};

function pct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(2)}%`;
}

function num(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(v)) return "—";
  return v.toFixed(digits);
}

async function patchCase(
  caseId: string,
  body: Record<string, unknown>,
): Promise<CaseDetail> {
  const res = await fetch(`/api/research/cases/${caseId}`, {
    method: "PATCH",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(await res.text());
  return res.json();
}

export function FactorAttachPanel({
  caseId,
  detail,
  onUpdated,
  onError,
}: {
  caseId: string;
  detail: CaseDetail;
  onUpdated: (d: CaseDetail) => void;
  onError: (msg: string | null) => void;
}) {
  const [open, setOpen] = useState(false);
  const [suggestions, setSuggestions] = useState<FactorSuggestionsPayload | null>(null);
  const [modelExpanded, setModelExpanded] = useState(false);
  const [loadingSuggest, setLoadingSuggest] = useState(false);
  const [query, setQuery] = useState("");
  const [library, setLibrary] = useState<FactorBrief[]>([]);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [submitting, setSubmitting] = useState(false);

  const existingIds = useMemo(
    () => new Set((detail.factor_ids || []).map(String)),
    [detail.factor_ids],
  );

  const loadSuggestions = useCallback(async () => {
    setLoadingSuggest(true);
    try {
      const res = await fetch(`/api/research/cases/${caseId}/factor-suggestions?limit=3`);
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as FactorSuggestionsPayload;
      setSuggestions(data);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoadingSuggest(false);
    }
  }, [caseId, onError]);

  const loadLibrary = useCallback(async () => {
    const q = new URLSearchParams({ limit: "100", sort: "abs_ic" });
    const res = await fetch(`/api/factors?${q}`);
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    const items = (data.items || []) as FactorBrief[];
    const needle = query.trim().toLowerCase();
    setLibrary(
      needle
        ? items.filter(
            (f) =>
              (f.name || "").toLowerCase().includes(needle) ||
              (f.formula || "").toLowerCase().includes(needle),
          )
        : items,
    );
  }, [query]);

  useEffect(() => {
    if (!open) return;
    void loadSuggestions();
  }, [open, loadSuggestions]);

  useEffect(() => {
    if (!open) return;
    const t = window.setTimeout(() => {
      void loadLibrary().catch((e: Error) => onError(e.message));
    }, 200);
    return () => window.clearTimeout(t);
  }, [open, loadLibrary, onError]);

  const toggle = (id: string | null | undefined) => {
    if (!id || existingIds.has(id)) return;
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const overlapSet = useMemo(
    () => new Set((suggestions?.overlap_ids || []).map(String)),
    [suggestions?.overlap_ids],
  );

  const renderSuggestionRow = (s: FactorSuggestion, keySuffix: string) => (
    <li key={`${s.name}-${keySuffix}`} className="flex items-center justify-between gap-2">
      <span className="text-[12px] text-ink">
        {s.name}
        {s.rank_by === "z" && s.z != null ? (
          <span className="ml-1 font-mono text-muted">
            z={num(s.z, 4)}
            {s.direction === "positive" ? " ↑" : s.direction === "negative" ? " ↓" : ""}
          </span>
        ) : null}
        {s.rank_by === "contribution" && s.contribution != null ? (
          <span className="ml-1 font-mono text-muted">c={num(s.contribution, 4)}</span>
        ) : null}
        {s.id && overlapSet.has(s.id) ? (
          <span className="ml-1">
            <Badge tone="muted">重合</Badge>
          </span>
        ) : null}
        {!s.id ? <span className="ml-1 text-warn">（未入库）</span> : null}
      </span>
      <Button
        type="button"
        size="sm"
        variant="ghost"
        disabled={!s.id || existingIds.has(s.id)}
        onClick={() => {
          if (s.id) toggle(s.id);
        }}
      >
        {s.id && selected.has(s.id) ? "已选" : existingIds.has(s.id || "") ? "已有" : "采纳"}
      </Button>
    </li>
  );

  const byZ = suggestions?.by_z || [];
  const byContribution = suggestions?.by_contribution || [];
  const suggestReason = suggestions?.reason;
  const hasSuggestions = byZ.length > 0 || byContribution.length > 0;

  const confirm = async () => {
    if (selected.size === 0) return;
    setSubmitting(true);
    onError(null);
    try {
      const updated = await patchCase(caseId, { factor_ids: [...selected] });
      onUpdated(updated);
      setSelected(new Set());
      setOpen(false);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setSubmitting(false);
    }
  };

  const hasFactors = Boolean(detail.completeness?.layers?.factors);

  return (
    <div className="mt-2 space-y-2">
      <Button type="button" variant="secondary" size="sm" onClick={() => setOpen((v) => !v)}>
        {hasFactors ? "追加支撑因子" : "补挂支撑因子"}
      </Button>
      {open ? (
        <div className="rounded-[6px] border border-line bg-base p-3 space-y-3">
          <div className="space-y-3">
            <div>
              <p className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted">
                个股特异因子（为什么是这只票）
              </p>
              {loadingSuggest ? (
                <p className="text-[12px] text-muted">加载建议…</p>
              ) : byZ.length === 0 ? (
                <p className="text-[12px] text-muted">
                  {suggestReason === "no_prediction"
                    ? "暂无预测记录"
                    : suggestReason === "no_cross_section"
                      ? "暂无截面数据，无法重算 z"
                      : "暂无个股特异因子建议"}
                </p>
              ) : (
                <ul className="space-y-1">{byZ.map((s) => renderSuggestionRow(s, "z"))}</ul>
              )}
            </div>
            <div>
              <button
                type="button"
                className="mb-1 flex w-full items-center justify-between text-left text-[11px] font-semibold uppercase tracking-wide text-muted"
                onClick={() => setModelExpanded((v) => !v)}
              >
                <span>模型主导因子（当前高权重）</span>
                <span>{modelExpanded ? "▾" : "▸"}</span>
              </button>
              {modelExpanded ? (
                byContribution.length === 0 ? (
                  <p className="text-[12px] text-muted">暂无 composite 贡献建议</p>
                ) : (
                  <ul className="space-y-1">
                    {byContribution.map((s) => renderSuggestionRow(s, "c"))}
                  </ul>
                )
              ) : null}
            </div>
            {!loadingSuggest && !hasSuggestions && suggestReason ? (
              <p className="text-[11px] text-muted">原因：{suggestReason}</p>
            ) : null}
          </div>
          <div>
            <p className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-muted">手动选择</p>
            <input
              className="mb-2 w-full rounded-[4px] border border-line bg-panel px-2 py-1 text-[12px] text-ink"
              placeholder="按名称/公式搜索"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <ul className="max-h-36 space-y-1 overflow-y-auto">
              {library.map((f) => (
                <li key={f.id}>
                  <label className="flex cursor-pointer items-center gap-2 text-[12px] text-ink">
                    <input
                      type="checkbox"
                      disabled={existingIds.has(f.id)}
                      checked={selected.has(f.id)}
                      onChange={() => toggle(f.id)}
                    />
                    <span>{f.name}</span>
                    {existingIds.has(f.id) ? <Badge tone="muted">已有</Badge> : null}
                  </label>
                </li>
              ))}
            </ul>
          </div>
          <div className="flex justify-end gap-2">
            <Button type="button" variant="ghost" size="sm" onClick={() => setOpen(false)}>
              取消
            </Button>
            <Button type="button" size="sm" disabled={selected.size === 0 || submitting} onClick={() => void confirm()}>
              {submitting ? "提交中…" : `确认补挂 (${selected.size})`}
            </Button>
          </div>
        </div>
      ) : null}
    </div>
  );
}

export function BacktestLinkPanel({
  caseId,
  detail,
  onUpdated,
  onError,
}: {
  caseId: string;
  detail: CaseDetail;
  onUpdated: (d: CaseDetail) => void;
  onError: (msg: string | null) => void;
}) {
  const [running, setRunning] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const firstFactor = useMemo(() => {
    const factors = detail.factors || [];
    return factors.find((f) => !f.missing && f.formula) || factors.find((f) => !f.missing);
  }, [detail.factors]);

  const runBacktest = async () => {
    if (!firstFactor?.formula) {
      setErr("请先补挂支撑因子（需含公式）");
      return;
    }
    setRunning(true);
    setErr(null);
    onError(null);
    try {
      let start: string | undefined;
      let end: string | undefined;
      try {
        const w = await fetchDefaultWindow();
        start = w.start;
        end = w.end;
      } catch {
        const r = presetRange("1y");
        start = r.start;
        end = r.end;
      }
      const runRes = await fetch("/api/backtests/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          factor_expression: firstFactor.formula,
          name: `案例${detail.symbol}证据回测`,
          start,
          end,
        }),
      });
      if (!runRes.ok) throw new Error(await runRes.text());
      const bt = await runRes.json();
      const btId = bt.id as string;
      const updated = await patchCase(caseId, { backtest_id: btId });
      onUpdated(updated);
    } catch (e) {
      const msg = e instanceof Error ? e.message : String(e);
      setErr(msg);
      onError(msg);
    } finally {
      setRunning(false);
    }
  };

  const hasBacktest = Boolean(detail.completeness?.layers?.backtest);
  const m = detail.backtest?.metrics;

  if (hasBacktest && detail.backtest && !detail.backtest.missing) {
    return (
      <div className="space-y-1">
        <p className="text-[13px] text-ink">
          {detail.backtest.name}（{detail.backtest.start_date} → {detail.backtest.end_date}）
        </p>
        {m ? (
          <p className="font-mono text-[11px] text-muted">
            年化 {pct(m.annual_return)}
            {m.excess_annual_return != null ? ` · 超额 ${pct(m.excess_annual_return)}` : ""}
            {m.sharpe != null ? ` · 夏普 ${num(m.sharpe)}` : ""}
          </p>
        ) : null}
      </div>
    );
  }

  return (
    <div className="mt-2 space-y-2">
      {!firstFactor ? (
        <p className="text-[12px] text-muted">发起回测前请先补挂支撑因子</p>
      ) : (
        <Button type="button" size="sm" variant="secondary" disabled={running} onClick={() => void runBacktest()}>
          {running ? "回测进行中…" : "发起回测"}
        </Button>
      )}
      {err ? <Banner tone="up">{err}</Banner> : null}
    </div>
  );
}
