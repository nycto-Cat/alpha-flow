/**
 * Signal-layer replay: mechanical (default) or LLM decision layer with as-of firewall.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ReactECharts from "echarts-for-react";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { Badge, Button, Card } from "../../components/ui";
import { fetchJson } from "../../lib/fetchJson";
import { useThemeTokens } from "../../styles/tokens";

type ExitMode = "rebalance" | "rule_based" | "conservative" | "aggressive";
type MarketFilter = "none" | "ma20" | "ma60" | "index_ma20" | "prediction_driven";
type DecisionMode = "mechanical" | "llm";

const KNOWLEDGE_CUTOFF = "2025-06-30";

type TradeStats = {
  closed_trades?: number;
  win_rate?: number;
  avg_win?: number;
  avg_loss?: number;
  expectancy_pct?: number;
  avg_hold_days?: number;
  fee_ratio_pct?: number;
  payoff_ratio?: number;
  exit_reason_dist?: Record<string, number>;
  sample_too_small?: boolean;
};

type SignalRun = {
  id: string;
  created_at?: string | null;
  params?: {
    start?: string;
    end?: string;
    top_k?: number;
    initial_cash?: number;
    max_position_pct?: number;
    universe?: string;
    exit_mode?: ExitMode;
    hold_days_max?: number;
    take_profit_pct?: number;
    stop_loss_pct?: number;
    max_entries_per_day?: number;
    market_filter?: MarketFilter;
    min_cash_reserve?: number | null;
    hard_stop_pct?: number;
    prediction_lookback_days?: number;
    prediction_hit_threshold?: number;
    prediction_min_samples?: number;
    prediction_bull_threshold?: number;
    trailing_enabled?: boolean;
    trail_activate_pct?: number;
    trail_pct?: number;
    decision_mode?: DecisionMode;
    llm_model?: string | null;
    contamination_risk?: boolean;
    knowledge_cutoff?: string;
  };
  status?: string;
  summary?: {
    annual_return?: number;
    sharpe?: number;
    max_drawdown?: number;
    cumulative_return?: number;
    excess_cumulative?: number;
    win_rate?: number;
    turnover?: number;
    n_days?: number;
    error?: string;
    warning?: string;
    trade_stats?: TradeStats;
    llm_stats?: {
      calls?: number;
      failures?: number;
      guard_blocked?: number;
      pool_rejected?: number;
      consult_veto?: number;
    };
    no_trade_reason_dist?: Record<string, number>;
    progress?: {
      done: number;
      total: number;
      current_date?: string;
    };
  };
  equity_series?: { trade_date: string; equity: number }[];
  benchmark_series?: { trade_date: string; equity: number }[];
  recent_daily?: SignalDaily[];
  daily?: SignalDaily[];
  daily_total?: number;
};

type NoTradeReasonItem = {
  code: string;
  count: number;
  label: string;
  detail?: string | null;
  symbols?: string[];
};

type NoTradeReasons = {
  counts?: Record<string, number>;
  items?: NoTradeReasonItem[];
  total?: number;
};

type SignalDaily = {
  trade_date: string;
  equity: number;
  cash: number;
  positions?: { symbol: string; quantity: number; cost?: number; close?: number }[];
  trades?: {
    side: string;
    symbol: string;
    quantity: number;
    price: number;
    amount?: number;
    fee?: number;
    reason?: string;
    entry_price?: number;
    entry_date?: string;
    ret_pct?: number;
    hold_days?: number;
  }[];
  skipped_buys?: {
    symbol: string;
    price: number;
    reason: string;
    need: number;
  }[];
  skipped_unaffordable?: {
    symbol: string;
    price: number;
    lot_cost: number;
    budget: number;
  }[];
  unfilled_slots?: number;
  raw_pool_n?: number;
  meta?: {
    filtered_price_max?: number;
    filtered_by_price_n?: number;
    effective_price_ceiling?: number;
    budget_ceiling?: number;
    per_symbol_budget?: number;
    budget_explain?: string;
    price_max_user?: number | null;
    price_missing?: string[];
    priced_n?: number;
    affordable_n?: number;
    pool_empty_reason?: string;
    composite_reason?: string;
    composite_long_n?: number;
    entry_blocked?: { affordable_n?: number; reasons?: Record<string, number> };
    no_trade_reasons?: NoTradeReasons;
    llm_chosen_symbol?: string;
    llm_chosen_symbols?: string[];
    llm?: {
      llm_chosen_symbol?: string;
      llm_chosen_symbols?: string[];
      action_rationale_mismatch?: { symbol?: string; side?: string; rationale?: string }[];
    };
    entries_blocked_by_regime?: number;
    regime_blocked?: boolean;
    regime_warning?: string;
    index_close?: number;
    index_ma?: number;
  };
  pool?: string[];
  pool_llm?: string[];
  pool_mechanical?: string[];
};

function pct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(2)}%`;
}

function pctNum(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${v.toFixed(2)}%`;
}

const NO_TRADE_REASON_LABELS: Record<string, string> = {
  llm_rejected: "LLM 拒绝",
  out_of_pool: "未入执行池",
  daily_limit: "当日新开仓上限",
  budget_insufficient: "预算不足一手",
  regime_blocked: "市场过滤拦截",
  parse_error: "决策解析失败",
  paused_by_reserve: "现金储备不足暂停开仓",
  budget_below_min_lot: "单笔预算低于池内最低单手",
  blocked_by_prediction: "预测战绩拦截",
};

function formatNoTradeReasonLine(item: NoTradeReasonItem): string {
  const label = item.label || NO_TRADE_REASON_LABELS[item.code] || item.code;
  const countSuffix = item.count > 1 ? ` ×${item.count}` : "";
  if (item.detail) {
    return `${label}：${item.detail}${countSuffix}`;
  }
  const symHint =
    item.symbols && item.symbols.length > 0
      ? `（${item.symbols.slice(0, 3).join(", ")}${item.symbols.length > 3 ? "…" : ""}）`
      : "";
  return `${label}${countSuffix}${symHint}`;
}

function formatSkippedBuy(s: SignalDaily["skipped_buys"] extends (infer U)[] | undefined ? U : never): string {
  const reason = s.reason === "regime_blocked"
    ? "市场过滤拦截"
    : s.reason === "daily_limit"
      ? "当日开仓上限"
      : s.reason === "lot_unaffordable"
        ? "预算不足一手"
        : s.reason || "跳过";
  if (s.need != null && !Number.isNaN(Number(s.need))) {
    return `跳过 ${s.symbol} @${s.price}（需≥${Number(s.need).toLocaleString("zh-CN")}，${reason}）`;
  }
  return `跳过 ${s.symbol} @${s.price}（${reason}）`;
}

function formatNum(v: number | null | undefined, opts?: Intl.NumberFormatOptions): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("zh-CN", opts);
}

function formatNoTradeReasons(meta?: SignalDaily["meta"]): string[] {
  const items = meta?.no_trade_reasons?.items;
  if (items && items.length > 0) {
    return items.map(formatNoTradeReasonLine);
  }
  const legacy = meta?.entry_blocked?.reasons;
  if (!legacy) return [];
  return Object.entries(legacy).map(([code, n]) => {
    const label = NO_TRADE_REASON_LABELS[code] || code;
    return n > 1 ? `${label} ×${n}` : label;
  });
}

function tradeReasonBadge(reason?: string): { label: string; tone: "fresh" | "down" | "muted" } | null {
  switch (reason) {
    case "take_profit":
      return { label: "止盈", tone: "fresh" };
    case "stop_loss":
      return { label: "止损", tone: "down" };
    case "expired":
      return { label: "到期", tone: "muted" };
    case "trailing":
      return { label: "移动止盈", tone: "fresh" };
    default:
      return null;
  }
}

function addCalendarDays(iso: string, delta: number): string {
  const d = new Date(`${iso.slice(0, 10)}T12:00:00`);
  d.setDate(d.getDate() + delta);
  return d.toISOString().slice(0, 10);
}

export function SignalReplayPanel({ onError }: { onError: (e: string | null) => void }) {
  const { tokens } = useThemeTokens();
  const [runs, setRuns] = useState<SignalRun[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => readStoredPageSize(20));
  const [selected, setSelected] = useState<SignalRun | null>(null);
  const [loading, setLoading] = useState(false);
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [latestTradeDate, setLatestTradeDate] = useState<string | null>(null);
  const [topK, setTopK] = useState(4);
  const [initialCash, setInitialCash] = useState(1_000_000);
  const [maxPositionPct, setMaxPositionPct] = useState(40);
  const [exitMode, setExitMode] = useState<ExitMode>("conservative");
  const [holdDaysMax, setHoldDaysMax] = useState(3);
  const [takeProfitPct, setTakeProfitPct] = useState(5);
  const [stopLossPct, setStopLossPct] = useState(2.5);
  const [maxEntriesPerDay, setMaxEntriesPerDay] = useState(2);
  const [minCashReserve, setMinCashReserve] = useState<string>("");
  const [hardStopPct, setHardStopPct] = useState(10);
  const [marketFilter, setMarketFilter] = useState<MarketFilter>("none");
  const [trailingEnabled, setTrailingEnabled] = useState(false);
  const [trailActivatePct, setTrailActivatePct] = useState(2);
  const [trailPct, setTrailPct] = useState(1.5);
  const [decisionMode, setDecisionMode] = useState<DecisionMode>("mechanical");
  const [llmModel, setLlmModel] = useState("");
  const [llmModelOptions, setLlmModelOptions] = useState<{ id: string; label: string }[]>([]);
  const [llmModelDefault, setLlmModelDefault] = useState("");
  const [compareRunB, setCompareRunB] = useState("");
  const [compareResult, setCompareResult] = useState<Record<string, unknown> | null>(null);
  const [matrixList, setMatrixList] = useState<
    { matrix_id: string; label?: string; status?: string; n_combos?: number; n_windows?: number }[]
  >([]);
  const [selectedMatrix, setSelectedMatrix] = useState<{
    matrix_id: string;
    anti_overfit_note?: string;
    top3_by_consistency?: Array<Record<string, unknown>>;
    table?: Array<Record<string, unknown>>;
  } | null>(null);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [runProgress, setRunProgress] = useState<{
    done: number;
    total: number;
    current_date?: string;
  } | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [dailyPage, setDailyPage] = useState(1);
  const [dailyPageSize, setDailyPageSize] = useState(() => readStoredPageSize(20));
  const selectedIdRef = useRef<string | null>(null);
  selectedIdRef.current = selected?.id ?? null;

  useEffect(() => {
    void fetchJson<{ items?: { id: string; label: string }[]; default?: string }>(
      "/api/research/signal-replay/llm-models",
      { retries: 1 },
    )
      .then((data) => {
        const items = data.items || [];
        setLlmModelOptions(items);
        const def = data.default || items[0]?.id || "";
        setLlmModelDefault(def);
        setLlmModel((prev) => prev || def);
      })
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    void fetchJson<{ items?: { trade_date: string }[] }>("/api/stocks/trade-dates?limit=1", {
      retries: 1,
    })
      .then((data) => {
        const latest = data.items?.[0]?.trade_date?.slice(0, 10);
        if (!latest) return;
        setLatestTradeDate(latest);
        setEnd((prev) => prev || latest);
        setStart((prev) => prev || addCalendarDays(latest, -90));
      })
      .catch(() => undefined);
  }, []);

  const loadMatrixList = useCallback(async () => {
    try {
      const data = await fetchJson<{ items?: typeof matrixList }>("/api/research/signal-replay-matrix");
      setMatrixList(data.items || []);
    } catch {
      /* ignore */
    }
  }, []);

  useEffect(() => {
    void loadMatrixList();
  }, [loadMatrixList]);

  const openMatrix = async (matrixId: string) => {
    try {
      const data = await fetchJson<typeof selectedMatrix>(
        `/api/research/signal-replay-matrix/${encodeURIComponent(matrixId)}`,
      );
      setSelectedMatrix(data);
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    }
  };

  const dateRangeInvalid = useMemo(() => {
    if (!start || !end) return true;
    return start >= end;
  }, [start, end]);

  const endAfterLatest = useMemo(() => {
    if (!end || !latestTradeDate) return false;
    return end > latestTradeDate;
  }, [end, latestTradeDate]);

  const priceCeilingPreview = useMemo(() => {
    const reserve = minCashReserve.trim() ? Math.max(0, Number(minCashReserve)) : 0;
    const byPct = (initialCash * maxPositionPct) / 100;
    const afterReserve = Math.max(0, initialCash - reserve);
    const budget = Math.min(byPct, afterReserve);
    const budgetCeiling = Math.floor(budget / 100);
    const budgetExplain = `min(总资金 ${initialCash.toLocaleString("zh-CN")} × ${maxPositionPct}%, 可用现金 − 储备) = ${budget.toLocaleString("zh-CN")}`;
    return { budget, budgetCeiling, effective: budgetCeiling, budgetExplain };
  }, [initialCash, maxPositionPct, minCashReserve]);

  const canStart = Boolean(start && end && !dateRangeInvalid && !endAfterLatest && !runningId);

  const contaminationWarning = useMemo(() => {
    if (decisionMode !== "llm" || !start) return null;
    if (start < KNOWLEDGE_CUTOFF) {
      return `窗口起始 ${start} 早于模型知识截止 ${KNOWLEDGE_CUTOFF}，结果可能含参数记忆污染；仅作快速迭代，非业绩承诺。`;
    }
    return null;
  }, [decisionMode, start]);

  const dateHint = useMemo(() => {
    if (!start || !end) return "正在加载最近交易日…";
    if (dateRangeInvalid) return "起始日期必须早于结束日期";
    if (endAfterLatest && latestTradeDate) {
      return `结束日期不能晚于最近交易日 ${latestTradeDate}`;
    }
    return null;
  }, [start, end, dateRangeInvalid, endAfterLatest, latestTradeDate]);

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
      const data = await fetchJson<{ items?: SignalRun[]; total?: number }>(
        `/api/research/signal-replay?${qs}`,
        { retries: 1 },
      );
      setRuns(Array.isArray(data.items) ? data.items : []);
      setTotal(Number(data.total ?? 0));
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [onError, page, pageSize]);

  useEffect(() => {
    void loadList();
  }, [loadList]);

  const openRun = useCallback(
    async (id: string, dPage = dailyPage, dSize = dailyPageSize) => {
      try {
        const qs = new URLSearchParams({ page: String(dPage), page_size: String(dSize) });
        const data = await fetchJson<SignalRun>(
          `/api/research/signal-replay/${encodeURIComponent(id)}?${qs}`,
          { retries: 1 },
        );
        setSelected(data);
        onError(null);
      } catch (e) {
        onError(e instanceof Error ? e.message : String(e));
      }
    },
    [dailyPage, dailyPageSize, onError],
  );

  useEffect(() => {
    if (!runningId) return;
    const poll = () => {
      if (document.hidden) return;
      void (async () => {
        try {
          const data = await fetchJson<SignalRun>(
            `/api/research/signal-replay/${encodeURIComponent(runningId)}`,
            { retries: 1 },
          );
          const prog = data.summary?.progress;
          if (prog && prog.total > 0) {
            setRunProgress(prog);
            setRuns((prev) =>
              prev.map((r) =>
                r.id === runningId
                  ? { ...r, status: data.status, summary: { ...r.summary, progress: prog } }
                  : r,
              ),
            );
          }
          if (selectedIdRef.current === runningId) {
            await openRun(runningId);
          }
          if (
            data.status === "done" ||
            data.status === "failed" ||
            data.status === "interrupted"
          ) {
            setRunningId(null);
            setRunProgress(null);
            await loadList();
            if (selectedIdRef.current === runningId) {
              await openRun(runningId);
            }
          }
        } catch {
          /* ignore poll errors */
        }
      })();
    };
    poll();
    const timer = window.setInterval(poll, 3000);
    return () => window.clearInterval(timer);
  }, [runningId, loadList, openRun]);

  const kickOff = async () => {
    if (!canStart) return;
    try {
      const data = await fetchJson<{ run_id?: string }>("/api/research/signal-replay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start,
          end,
          top_k: topK,
          initial_cash: initialCash,
          max_position_pct: maxPositionPct,
          exit_mode: exitMode,
          hold_days_max: holdDaysMax,
          take_profit_pct: takeProfitPct,
          stop_loss_pct: stopLossPct,
          max_entries_per_day: maxEntriesPerDay,
          market_filter: marketFilter,
          ...(minCashReserve.trim() ? { min_cash_reserve: Number(minCashReserve) } : {}),
          ...(exitMode === "aggressive" ? { hard_stop_pct: hardStopPct } : {}),
          trailing_enabled: trailingEnabled,
          trail_activate_pct: trailActivatePct,
          trail_pct: trailPct,
          decision_mode: decisionMode,
          ...(decisionMode === "llm" && llmModel.trim() ? { llm_model: llmModel.trim() } : {}),
        }),
      });
      const rid = String(data.run_id || "");
      if (!rid) throw new Error("missing run_id");
      setRunningId(rid);
      setRunProgress(null);
      await loadList();
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    }
  };

  const deleteRun = async (id: string) => {
    if (!window.confirm("确认删除该信号层回放？")) return;
    setDeletingId(id);
    try {
      const res = await fetch(`/api/research/signal-replay/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error(await res.text());
      if (selected?.id === id) setSelected(null);
      await loadList();
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setDeletingId(null);
    }
  };

  const chartOption = useMemo(() => {
    const eq = selected?.equity_series || [];
    const bench = selected?.benchmark_series || [];
    const dates = eq.map((d) => d.trade_date);
    return {
      tooltip: { trigger: "axis" },
      legend: { textStyle: { color: tokens.text.muted, fontSize: 11 } },
      grid: { left: 56, right: 24, top: 36, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        name: "净值",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      series: [
        {
          name: "策略净值",
          type: "line",
          data: eq.map((d) => d.equity),
          showSymbol: false,
          lineStyle: { color: tokens.accent, width: 2 },
        },
        {
          name: "沪深300",
          type: "line",
          data: bench.map((d) => d.equity),
          showSymbol: false,
          lineStyle: { color: tokens.info, width: 1.5 },
        },
      ],
    };
  }, [selected, tokens]);

  const summary = selected?.summary;
  const detailProgress =
    selected?.status === "running"
      ? selected.summary?.progress || runProgress
      : null;
  const progressPct =
    detailProgress && detailProgress.total > 0
      ? Math.min(100, Math.round((detailProgress.done / detailProgress.total) * 100))
      : runProgress && runProgress.total > 0
        ? Math.min(100, Math.round((runProgress.done / runProgress.total) * 100))
        : 0;
  const dailyRows =
    selected?.daily?.length ? selected.daily : selected?.recent_daily || [];
  const showDailySection =
    Boolean(selected?.status === "running" || dailyRows.length > 0);
  const showEquityChart = (selected?.equity_series?.length || 0) >= 1;
  const tradeStats = summary?.trade_stats;
  const payoffRatio =
    tradeStats?.payoff_ratio != null
      ? tradeStats.payoff_ratio
      : tradeStats?.avg_win != null &&
          tradeStats?.avg_loss != null &&
          tradeStats.avg_loss < 0
        ? tradeStats.avg_win / Math.abs(tradeStats.avg_loss)
        : null;
  const runBudgetMeta = dailyRows[0]?.meta;
  const runMaxPositionPct = selected?.params?.max_position_pct ?? 40;
  const runPriceCeiling =
    runBudgetMeta?.effective_price_ceiling ??
    (selected?.params?.initial_cash != null
      ? Math.floor(
          (selected.params.initial_cash * runMaxPositionPct) / 100 / 100,
        )
      : null);

  return (
    <div className="space-y-4 rounded-[8px] border border-line bg-panel/40 p-4">
      <div>
        <h3 className="text-[14px] font-medium text-ink">Agent 回测</h3>
        <p className="mt-1 text-[12px] text-muted">
          <strong className="font-normal text-ink">mechanical</strong> = 信号层验证：候选池 as-of 重建（composite ∩
          非流出 ∩ 无背离）+ 等权 TopK，无 LLM。
          <strong className="font-normal text-ink"> llm</strong> = 决策层验证：同候选池 + LLM 挑选/拒绝 + 四段式
          rationale（as-of 防火墙 + 知识截止守卫）。历史回放是迭代工具，最终裁判为模拟盘与前向验证。
        </p>
      </div>

      {contaminationWarning ? (
        <p className="rounded border border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn">
          {contaminationWarning}
        </p>
      ) : null}

      <div className="flex flex-wrap items-end gap-3">
        <label className="text-[12px] text-muted">
          决策模式
          <select
            value={decisionMode}
            onChange={(e) => setDecisionMode(e.target.value as DecisionMode)}
            className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
          >
            <option value="mechanical">mechanical（信号层）</option>
            <option value="llm">llm（决策层）</option>
          </select>
        </label>
        {decisionMode === "llm" ? (
          <label className="text-[12px] text-muted">
            LLM 模型
            <select
              value={llmModel || llmModelDefault}
              onChange={(e) => setLlmModel(e.target.value)}
              className="ml-1 max-w-[240px] rounded border border-line bg-elevated px-2 py-1 text-ink"
            >
              {(llmModelOptions.length > 0
                ? llmModelOptions
                : llmModelDefault
                  ? [{ id: llmModelDefault, label: llmModelDefault }]
                  : []
              ).map((m) => (
                <option key={m.id} value={m.id}>
                  {m.label}
                  {m.id === llmModelDefault ? "（.env 默认）" : ""}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <label className="text-[12px] text-muted">
          起始
          <input
            type="date"
            value={start}
            onChange={(e) => setStart(e.target.value)}
            className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
          />
        </label>
        <label className="text-[12px] text-muted">
          结束
          <input
            type="date"
            value={end}
            onChange={(e) => setEnd(e.target.value)}
            className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
          />
        </label>
        <label className="text-[12px] text-muted">
          TopK
          <input
            type="number"
            min={1}
            max={20}
            value={topK}
            onChange={(e) => setTopK(Number(e.target.value))}
            className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
          />
        </label>
        <div className="flex flex-col gap-0.5">
          <label className="text-[12px] text-muted">
            初始资金
            <input
              type="number"
              min={1000}
              step={10000}
              value={initialCash}
              onChange={(e) => setInitialCash(Number(e.target.value))}
              className="ml-1 w-28 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
            />
          </label>
          <p className="text-[11px] leading-snug text-muted">
            单笔预算 = min(总资金×单仓上限%, 可用现金−最低储备)；池构建时自动过滤超出可负担单价的标的
          </p>
        </div>
        <label className="text-[12px] text-muted">
          单仓上限%
          <input
            type="number"
            min={5}
            max={100}
            step={5}
            value={maxPositionPct}
            onChange={(e) => setMaxPositionPct(Number(e.target.value))}
            className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
          />
        </label>
        <div className="flex flex-col gap-0.5">
          <p className="text-[12px] text-muted">
            可负担价格上限（只读）：约{" "}
            <span className="font-num text-ink">{priceCeilingPreview.effective}</span> 元/股
          </p>
          <p className="text-[11px] leading-snug text-muted">{priceCeilingPreview.budgetExplain}</p>
        </div>
        <label className="text-[12px] text-muted">
          最低现金储备（可选）
          <input
            type="number"
            min={0}
            step={1000}
            placeholder="默认=池内最低单手"
            value={minCashReserve}
            onChange={(e) => setMinCashReserve(e.target.value)}
            className="ml-1 w-28 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
          />
        </label>
        <label className="text-[12px] text-muted">
          市场过滤
          <select
            value={marketFilter}
            onChange={(e) => setMarketFilter(e.target.value as MarketFilter)}
            className="ml-1 max-w-[220px] rounded border border-line bg-elevated px-2 py-1 text-ink"
          >
            <option value="none">无</option>
            <option value="index_ma20">指数 MA20（沪深300低于均线不开仓）</option>
            <option value="ma60">指数 MA60</option>
            <option value="prediction_driven">预测战绩驱动（冷启动回退 MA20）</option>
          </select>
        </label>
        {marketFilter === "prediction_driven" ? (
          <p className="text-[11px] text-muted">
            样本不足时自动回退 index_ma20；通过命中率闸门后按最新看多比例放行/拦截开仓。
          </p>
        ) : null}
        <label className="text-[12px] text-muted">
          退出模式
          <select
            value={exitMode}
            onChange={(e) => setExitMode(e.target.value as ExitMode)}
            className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
          >
            <option value="rebalance">每日再平衡</option>
            <option value="conservative">保守（止盈/止损/持有上限）</option>
            <option value="rule_based">保守（兼容旧值 rule_based）</option>
            <option value="aggressive">激进（LLM 退出 + 硬止损兜底）</option>
          </select>
        </label>
        <Button size="sm" disabled={!canStart} onClick={() => void kickOff()}>
          {runningId ? "运行中…" : "启动回放"}
        </Button>
      </div>
      {dateHint ? <p className="text-[12px] text-down">{dateHint}</p> : null}

      {exitMode === "conservative" || exitMode === "rule_based" || exitMode === "aggressive" ? (
        <div className="flex flex-wrap items-end gap-3 rounded-[8px] border border-line bg-panel/60 px-3 py-2">
          {exitMode === "aggressive" ? (
            <label className="text-[12px] text-muted">
              硬止损%
              <input
                type="number"
                min={1}
                max={50}
                step={1}
                value={hardStopPct}
                onChange={(e) => setHardStopPct(Number(e.target.value))}
                className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
              />
            </label>
          ) : null}
          <label className="text-[12px] text-muted">
            止盈%
            <input
              type="number"
              min={0.1}
              step={0.5}
              value={takeProfitPct}
              onChange={(e) => setTakeProfitPct(Number(e.target.value))}
              className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
            />
          </label>
          <label className="text-[12px] text-muted">
            止损%
            <input
              type="number"
              min={0.1}
              step={0.5}
              value={stopLossPct}
              onChange={(e) => setStopLossPct(Number(e.target.value))}
              className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
            />
          </label>
          <label className="text-[12px] text-muted">
            持有上限(日)
            <input
              type="number"
              min={1}
              max={60}
              value={holdDaysMax}
              onChange={(e) => setHoldDaysMax(Number(e.target.value))}
              className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
            />
          </label>
          <label className="text-[12px] text-muted">
            日新开仓上限
            <input
              type="number"
              min={1}
              max={20}
              value={maxEntriesPerDay}
              onChange={(e) => setMaxEntriesPerDay(Number(e.target.value))}
              className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
            />
          </label>
          <label className="flex items-center gap-1 text-[12px] text-muted">
            <input
              type="checkbox"
              checked={trailingEnabled}
              onChange={(e) => setTrailingEnabled(e.target.checked)}
            />
            移动止盈
          </label>
          {trailingEnabled ? (
            <>
              <label className="text-[12px] text-muted">
                激活%
                <input
                  type="number"
                  min={0.1}
                  step={0.5}
                  value={trailActivatePct}
                  onChange={(e) => setTrailActivatePct(Number(e.target.value))}
                  className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
                />
              </label>
              <label className="text-[12px] text-muted">
                回撤%
                <input
                  type="number"
                  min={0.1}
                  step={0.5}
                  value={trailPct}
                  onChange={(e) => setTrailPct(Number(e.target.value))}
                  className="ml-1 w-16 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
                />
              </label>
            </>
          ) : null}
        </div>
      ) : null}

      <div className="rounded-[8px] border border-line bg-panel/40 p-3">
        <div className="mb-2 flex items-center justify-between gap-2">
          <p className="text-[13px] font-medium text-ink">参数矩阵结果</p>
          <Button size="sm" variant="ghost" onClick={() => void loadMatrixList()}>
            刷新
          </Button>
        </div>
        <p className="mb-2 text-[11px] text-warn">
          单窗口最优 ≠ 可采纳。采纳标准 = 跨窗口超额同号为正且期望值 &gt; 0。
        </p>
        {matrixList.length === 0 ? (
          <p className="text-[12px] text-muted">暂无矩阵结果（由 scripts/run_replay_matrix.py 生成）</p>
        ) : (
          <ul className="space-y-1 text-[12px]">
            {matrixList.map((m) => (
              <li key={m.matrix_id} className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="text-accent hover:underline"
                  onClick={() => void openMatrix(m.matrix_id)}
                >
                  {m.label || m.matrix_id}
                </button>
                <span className="text-muted">
                  {m.status} · {m.n_combos}×{m.n_windows}
                </span>
              </li>
            ))}
          </ul>
        )}
        {selectedMatrix ? (
          <div className="mt-3 space-y-2 border-t border-line pt-3">
            <p className="text-[12px] font-medium text-ink">矩阵 {selectedMatrix.matrix_id}</p>
            {(selectedMatrix.top3_by_consistency || []).slice(0, 3).map((row, i) => (
              <div key={i} className="rounded border border-line bg-elevated/40 px-2 py-1 text-[11px]">
                <span className="font-medium text-ink">{String(row.combo_label || row.combo_key)}</span>
                <span className="ml-2 text-muted">
                  一致性 {String(row.consistency_score)} · expired占比{" "}
                  {row.expired_share != null
                    ? `${(Number(row.expired_share) * 100).toFixed(0)}%`
                    : "—"}
                </span>
              </div>
            ))}
          </div>
        ) : null}
      </div>

      {runningId || selected?.status === "running" ? (
        <p className="rounded border border-line bg-panel/60 px-3 py-2 text-[12px] text-muted">
          任务运行中，数据可能延迟；已完成交易日会逐步写入，请稍候刷新。
        </p>
      ) : null}

      {runningId ? (
        <div className="rounded-[8px] border border-line bg-panel px-3 py-2">
          <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
            <span className="text-ink">
              {runProgress
                ? `回放进度：第 ${runProgress.done}/${runProgress.total} 天`
                : "回放启动中…"}
            </span>
            {runProgress?.current_date ? (
              <span className="font-num text-muted">{runProgress.current_date}</span>
            ) : null}
          </div>
          <div
            className="mt-2 h-2 overflow-hidden rounded-full bg-elevated"
            role="progressbar"
            aria-valuenow={runProgress?.done ?? 0}
            aria-valuemin={0}
            aria-valuemax={runProgress?.total ?? 100}
            aria-label="信号层回放进度"
          >
            <div
              className="h-full rounded-full bg-accent transition-[width] duration-300"
              style={{ width: `${progressPct}%` }}
            />
          </div>
          {runProgress ? (
            <p className="mt-1 font-num text-[11px] text-muted">{progressPct}%</p>
          ) : null}
        </div>
      ) : null}

      <Card className="p-3">
        <div className="mb-2 flex items-center justify-between">
          <span className="text-[13px] font-medium text-ink">回放列表</span>
          {loading ? <span className="text-[11px] text-muted">加载中…</span> : null}
        </div>
        <div className="overflow-x-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="text-muted">
              <tr className="border-b border-line">
                <th className="py-1.5 pr-2 font-normal">区间</th>
                <th className="py-1.5 pr-2 font-normal">状态</th>
                <th className="py-1.5 pr-2 font-normal text-right">累计</th>
                <th className="py-1.5 pr-2 font-normal text-right">超额</th>
                <th className="py-1.5 font-normal" />
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id} className="border-b border-line/60">
                  <td className="py-1.5 pr-2 font-num">
                    {r.params?.start} — {r.params?.end}
                  </td>
                  <td className="py-1.5 pr-2">
                    <Badge
                      tone={
                        r.status === "done" ? "fresh" : r.status === "failed" ? "down" : "muted"
                      }
                    >
                      {r.status === "running" && r.summary?.progress
                        ? `${r.summary.progress.done}/${r.summary.progress.total}`
                        : r.status || "—"}
                    </Badge>
                  </td>
                  <td className="py-1.5 pr-2 text-right font-num">
                    {pct(r.summary?.cumulative_return)}
                  </td>
                  <td className="py-1.5 pr-2 text-right font-num">
                    {pct(r.summary?.excess_cumulative)}
                  </td>
                  <td className="py-1.5 text-right">
                    <button
                      type="button"
                      className="mr-2 text-accent hover:underline"
                      onClick={() => void openRun(r.id)}
                    >
                      查看
                    </button>
                    <button
                      type="button"
                      className="text-down hover:underline disabled:opacity-50"
                      disabled={deletingId === r.id}
                      onClick={() => void deleteRun(r.id)}
                    >
                      删除
                    </button>
                  </td>
                </tr>
              ))}
              {runs.length === 0 ? (
                <tr>
                  <td colSpan={5} className="py-6 text-center text-muted">
                    暂无回放记录
                  </td>
                </tr>
              ) : null}
            </tbody>
          </table>
        </div>
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={setPage}
          onPageSizeChange={(s) => {
            setPageSize(s);
            setPage(1);
          }}
        />
      </Card>

      {selected ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            <Badge
              tone={
                selected.status === "done"
                  ? "fresh"
                  : selected.status === "failed"
                    ? "down"
                    : "muted"
              }
            >
              {selected.status === "running" && detailProgress
                ? `running ${detailProgress.done}/${detailProgress.total}`
                : selected.status}
            </Badge>
            <span className="text-[12px] text-muted font-num">
              {selected.params?.start} — {selected.params?.end}
            </span>
          </div>

          {selected.status === "running" && detailProgress ? (
            <div className="rounded-[8px] border border-line bg-panel px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2 text-[12px]">
                <span className="text-ink">
                  回放进度：第 {detailProgress.done}/{detailProgress.total} 天
                </span>
                {detailProgress.current_date ? (
                  <span className="font-num text-muted">{detailProgress.current_date}</span>
                ) : null}
              </div>
              <div
                className="mt-2 h-2 overflow-hidden rounded-full bg-elevated"
                role="progressbar"
                aria-valuenow={detailProgress.done}
                aria-valuemin={0}
                aria-valuemax={detailProgress.total}
                aria-label="信号层回放进度"
              >
                <div
                  className="h-full rounded-full bg-accent transition-[width] duration-300"
                  style={{ width: `${progressPct}%` }}
                />
              </div>
              <p className="mt-1 font-num text-[11px] text-muted">{progressPct}% · 以下为已写入部分结果</p>
            </div>
          ) : null}

          {selected.status === "failed" && selected.summary?.error ? (
            <p className="rounded border border-down/30 bg-down/10 px-3 py-2 text-[12px] text-down">
              {selected.summary.error}
            </p>
          ) : null}

          {summary?.warning && selected.status === "done" ? (
            <p className="rounded border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-warn">
              {summary.warning}
            </p>
          ) : null}

          {selected.params ? (
            <div className="rounded-[8px] border border-line bg-panel/60 px-3 py-2 text-[12px] text-muted">
              <span className="text-ink">价格过滤：</span>
              单仓上限 {runMaxPositionPct}%
              {runPriceCeiling != null ? (
                <>
                  {" "}
                  · 有效单价上限{" "}
                  <span className="font-num text-ink">{runPriceCeiling}</span> 元/股
                </>
              ) : null}
              {runBudgetMeta?.budget_explain ? (
                <span className="ml-1">（{runBudgetMeta.budget_explain}）</span>
              ) : null}
            </div>
          ) : null}

          {summary && selected.status === "done" ? (
            <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
              {[
                ["年化", pct(summary.annual_return)],
                ["夏普", summary.sharpe?.toFixed(2) ?? "—"],
                ["最大回撤", pct(summary.max_drawdown)],
                ["累计收益", pct(summary.cumulative_return)],
                ["超额(vs300)", pct(summary.excess_cumulative)],
                ["日胜率", pct(summary.win_rate)],
              ].map(([label, val]) => (
                <article key={label} className="rounded-[8px] border border-line bg-panel px-3 py-2">
                  <p className="text-[11px] text-muted">{label}</p>
                  <p className="font-num mt-1 text-[18px] text-ink">{val}</p>
                </article>
              ))}
            </div>
          ) : null}

          {summary?.no_trade_reason_dist &&
          Object.keys(summary.no_trade_reason_dist).length > 0 &&
          selected.status === "done" ? (
            <div className="rounded-[8px] border border-line bg-panel/60 px-3 py-2">
              <p className="text-[13px] font-medium text-ink">未成交原因分布（全 run）</p>
              <p className="mt-1 text-[12px] text-muted">
                {Object.entries(summary.no_trade_reason_dist)
                  .map(([code, n]) => {
                    const label = NO_TRADE_REASON_LABELS[code] || code;
                    return `${label} ${n}`;
                  })
                  .join(" · ")}
              </p>
            </div>
          ) : null}

          {selected.params?.exit_mode !== "rebalance" && tradeStats && selected.status === "done" ? (
            <div className="space-y-2 rounded-[8px] border border-line bg-panel/60 p-3">
              <div className="flex flex-wrap items-center gap-2">
                <p className="text-[13px] font-medium text-ink">交易统计 (trade_stats)</p>
                {tradeStats.sample_too_small ? (
                  <Badge tone="warn">样本过少（&lt;5笔）</Badge>
                ) : null}
              </div>
              <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-6">
                {[
                  ["已平仓", String(tradeStats.closed_trades ?? 0)],
                  ["胜率", pct(tradeStats.win_rate)],
                  ["期望值", pctNum(tradeStats.expectancy_pct)],
                  ["盈亏比", payoffRatio != null ? payoffRatio.toFixed(2) : "—"],
                  ["均持有(日)", tradeStats.avg_hold_days?.toFixed(1) ?? "—"],
                  ["费用占比", pctNum(tradeStats.fee_ratio_pct)],
                ].map(([label, val]) => (
                  <article key={label} className="rounded-[8px] border border-line bg-panel px-3 py-2">
                    <p className="text-[11px] text-muted">{label}</p>
                    <p className="font-num mt-1 text-[18px] text-ink">{val}</p>
                  </article>
                ))}
              </div>
              {tradeStats.exit_reason_dist ? (
                <p className="text-[12px] text-muted">
                  退出分布：
                  {Object.entries(tradeStats.exit_reason_dist)
                    .map(([k, n]) => `${k} ${n}`)
                    .join(" · ") || "—"}
                </p>
              ) : null}
            </div>
          ) : selected.status === "done" && selected.params?.exit_mode !== "rebalance" ? (
            <p className="text-[12px] text-muted">暂无 trade_stats（需 conservative/aggressive 模式且含平仓）</p>
          ) : null}

          {selected.params?.decision_mode === "llm" && summary?.llm_stats && selected.status === "done" ? (
            <div className="space-y-2 rounded-[8px] border border-line bg-panel/60 p-3">
              <p className="text-[13px] font-medium text-ink">LLM 决策统计</p>
              <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-5">
                {[
                  ["调用", String(summary.llm_stats.calls ?? 0)],
                  ["失败/超时", String(summary.llm_stats.failures ?? 0)],
                  ["guard 拦截", String(summary.llm_stats.guard_blocked ?? 0)],
                  ["池内拒绝", String(summary.llm_stats.pool_rejected ?? 0)],
                  ["会诊 veto", String(summary.llm_stats.consult_veto ?? 0)],
                ].map(([label, val]) => (
                  <article key={label} className="rounded-[8px] border border-line bg-panel px-3 py-2">
                    <p className="text-[11px] text-muted">{label}</p>
                    <p className="font-num mt-1 text-[18px] text-ink">{val}</p>
                  </article>
                ))}
              </div>
              {selected.params?.contamination_risk ? (
                <p className="text-[12px] text-warn">
                  本 run 标记 contamination_risk：窗口与模型知识记忆可能重叠；若 LLM 显著优于 mechanical，应警惕污染而非庆祝。
                </p>
              ) : null}
            </div>
          ) : null}

          {selected?.status === "done" ? (
            <div className="flex flex-wrap items-end gap-2 rounded-[8px] border border-line bg-panel/40 p-3">
              <p className="text-[12px] text-muted">A/B 对比（选另一 run）：</p>
              <select
                value={compareRunB}
                onChange={(e) => setCompareRunB(e.target.value)}
                className="rounded border border-line bg-elevated px-2 py-1 text-[12px] text-ink"
              >
                <option value="">— 选择 run —</option>
                {runs
                  .filter((r) => r.id !== selected.id && r.status === "done")
                  .map((r) => (
                    <option key={r.id} value={r.id}>
                      {r.params?.decision_mode || "mechanical"} {r.params?.start}—{r.params?.end} ({r.id.slice(0, 8)})
                    </option>
                  ))}
              </select>
              <Button
                variant="secondary"
                size="sm"
                disabled={!compareRunB}
                onClick={() => {
                  void fetchJson<Record<string, unknown>>(
                    `/api/research/signal-replay/compare?run_a=${encodeURIComponent(selected.id)}&run_b=${encodeURIComponent(compareRunB)}`,
                  )
                    .then(setCompareResult)
                    .catch((e) => onError(e instanceof Error ? e.message : String(e)));
                }}
              >
                并排对比
              </Button>
              {compareResult ? (
                <p className="w-full text-[12px] text-muted">
                  LLM 增值（超额差）{" "}
                  <span className="font-num text-ink">
                    {pct(Number(compareResult.llm_alpha))}
                  </span>
                  · mechanical 超额 {pct(Number(compareResult.mechanical_excess))} · llm 超额{" "}
                  {pct(Number(compareResult.llm_excess))}
                </p>
              ) : null}
            </div>
          ) : null}

          {showEquityChart ? (
            <Card className="p-3">
              <p className="mb-2 text-[13px] font-medium text-ink">
                净值曲线 vs 沪深300
                {selected.status === "running" ? (
                  <span className="ml-2 text-[11px] font-normal text-muted">（进行中）</span>
                ) : null}
              </p>
              <ReactECharts option={chartOption} style={{ height: 280 }} notMerge lazyUpdate />
            </Card>
          ) : null}

          {showDailySection ? (
            <Card className="p-3">
              <p className="mb-2 text-[13px] font-medium text-ink">逐日持仓与成交</p>
              {dailyRows.length === 0 ? (
                <p className="py-6 text-center text-[12px] text-muted">回放进行中，等待首批数据写入…</p>
              ) : (
              <div className="max-h-[480px] overflow-y-auto">
                <table className="w-full text-left text-[12px]">
                  <thead className="sticky top-0 bg-panel text-muted">
                    <tr className="border-b border-line">
                      <th className="py-1.5 pr-2 font-normal">日期</th>
                      <th className="py-1.5 pr-2 font-normal text-right">净值</th>
                      <th className="py-1.5 pr-2 font-normal">候选池</th>
                      <th className="py-1.5 pr-2 font-normal">成交</th>
                      <th className="py-1.5 font-normal">持仓</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(dailyRows).map(
                      (d) => (
                        <tr key={d.trade_date} className="border-b border-line/60 align-top">
                          <td className="py-1.5 pr-2 font-num">{d.trade_date}</td>
                          <td className="py-1.5 pr-2 text-right font-num">
                            {formatNum(d.equity, { maximumFractionDigits: 2 })}
                          </td>
                          <td className="py-1.5 pr-2 text-[11px] text-muted">
                            <div>
                              池 {d.raw_pool_n ?? 0} 只 → 价格过滤 {d.meta?.filtered_by_price_n ?? 0} 只
                              {d.meta?.effective_price_ceiling != null ? (
                                <>
                                  （上限 {d.meta.effective_price_ceiling} 元
                                  {d.meta.budget_explain ? `，${d.meta.budget_explain}` : ""}）
                                </>
                              ) : null}{" "}
                              → 可负担 {d.meta?.affordable_n ?? (d.pool || []).length} 只 → 目标{" "}
                              {(d.pool || []).length} 只
                              {d.meta?.llm_chosen_symbol ? (
                                <span className="ml-1 text-ink">
                                  （LLM: {d.meta.llm_chosen_symbol}）
                                </span>
                              ) : null}
                            </div>
                            {d.meta?.pool_empty_reason ? (
                              <div className="text-warn">池空原因：{d.meta.pool_empty_reason}</div>
                            ) : null}
                            {d.meta?.composite_reason ? (
                              <div className="text-[10px]">composite：{d.meta.composite_reason}</div>
                            ) : null}
                            {formatNoTradeReasons(d.meta).map((line, i) => (
                              <div key={`${d.trade_date}-ntr-${i}`} className="text-warn">
                                {line}
                              </div>
                            ))}
                            {(d.meta?.entries_blocked_by_regime ?? 0) > 0 &&
                            !d.meta?.no_trade_reasons?.counts?.regime_blocked ? (
                              <div className="text-warn">
                                市场过滤拦截开仓 {d.meta?.entries_blocked_by_regime} 笔
                                {d.meta?.regime_warning ? `（${d.meta.regime_warning}）` : ""}
                              </div>
                            ) : null}
                            {(d.pool || []).length > 0 ? (
                              <div>
                                {(d.pool || []).slice(0, 6).join(", ")}
                                {(d.pool || []).length > 6 ? ` +${(d.pool || []).length - 6}` : ""}
                                {d.pool_mechanical &&
                                d.pool_mechanical.length > 0 &&
                                selected?.params?.decision_mode === "llm" ? (
                                  <span className="ml-1 text-[10px] text-muted">
                                    机械池: {d.pool_mechanical.slice(0, 3).join(", ")}
                                  </span>
                                ) : null}
                              </div>
                            ) : (d.raw_pool_n ?? 0) === 0 ? (
                              <div className="text-warn">池为空</div>
                            ) : (
                              <div className="text-warn">无可选目标</div>
                            )}
                            {(d.meta?.price_missing?.length ?? 0) > 0 ? (
                              <div className="text-warn">
                                缺价 {d.meta?.price_missing?.length}：
                                {(d.meta?.price_missing || []).slice(0, 4).join(", ")}
                                {(d.meta?.price_missing?.length ?? 0) > 4
                                  ? ` +${(d.meta?.price_missing?.length ?? 0) - 4}`
                                  : ""}
                              </div>
                            ) : null}
                          </td>
                          <td className="py-1.5 pr-2 text-[11px]">
                            {(d.trades || []).map((t, i) => {
                              const rb = tradeReasonBadge(t.reason);
                              return (
                                <div key={`${d.trade_date}-${i}`} className="flex flex-wrap items-center gap-1">
                                  <span>
                                    {t.side} {t.symbol} ×{t.quantity} @{t.price}
                                    {t.ret_pct != null ? (
                                      <span className="ml-1 font-num text-muted">
                                        ({t.ret_pct > 0 ? "+" : ""}
                                        {t.ret_pct.toFixed(2)}%)
                                      </span>
                                    ) : null}
                                  </span>
                                  {rb ? <Badge tone={rb.tone}>{rb.label}</Badge> : null}
                                </div>
                              );
                            })}
                            {(d.skipped_unaffordable || []).length > 0 ? (
                              <details className="text-[10px] text-muted">
                                <summary className="cursor-pointer text-warn">
                                  预算内但一手仍不足 ({d.skipped_unaffordable!.length})
                                </summary>
                                {(d.skipped_unaffordable || []).map((s, i) => (
                                  <div key={`${d.trade_date}-unaff-${i}`}>
                                    {s.symbol} @{s.price}（需≥{formatNum(s.lot_cost)}，预算
                                    {formatNum(s.budget)}）
                                  </div>
                                ))}
                              </details>
                            ) : null}
                            {(d.skipped_buys || []).map((s, i) => (
                              <div
                                key={`${d.trade_date}-skip-${i}`}
                                className="text-warn"
                                title="执行阶段未成交"
                              >
                                {formatSkippedBuy(s)}
                              </div>
                            ))}
                            {(d.unfilled_slots ?? 0) > 0 ? (
                              <div className="text-muted">未填满 {d.unfilled_slots} 个仓位</div>
                            ) : null}
                            {(d.trades || []).length === 0 &&
                            (d.skipped_buys || []).length === 0 &&
                            (d.skipped_unaffordable || []).length === 0
                              ? "—"
                              : null}
                          </td>
                          <td className="py-1.5 text-[11px]">
                            {(d.positions || []).map((p) => (
                              <div key={p.symbol}>
                                {p.symbol} ×{p.quantity}
                              </div>
                            ))}
                            {(d.positions || []).length === 0 ? "—" : null}
                          </td>
                        </tr>
                      ),
                    )}
                  </tbody>
                </table>
              </div>
              )}
              {selected.daily_total != null && selected.daily_total > dailyRows.length ? (
                <Pagination
                  page={dailyPage}
                  pageSize={dailyPageSize}
                  total={selected.daily_total}
                  onPageChange={(p) => {
                    setDailyPage(p);
                    if (selected.id) void openRun(selected.id, p, dailyPageSize);
                  }}
                  onPageSizeChange={(s) => {
                    setDailyPageSize(s);
                    setDailyPage(1);
                    if (selected.id) void openRun(selected.id, 1, s);
                  }}
                />
              ) : null}
            </Card>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}
