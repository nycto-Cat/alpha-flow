/**
 * Walk-forward T+1 prediction replay panel (list + charts + A/B compare).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import ReactECharts from "echarts-for-react";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { Badge, Button, Card } from "../../components/ui";
import { accentAlpha, useThemeTokens } from "../../styles/tokens";
import { cnDaysAgoYmd, cnTodayYmd } from "../../lib/dataAsOf";

type ReplayMode = "pit" | "apriori" | "research";

type ReplayRun = {
  id: string;
  start_date: string;
  end_date: string;
  params?: Record<string, unknown>;
  ab_label?: string | null;
  ab_group_id?: string | null;
  contamination_risk?: boolean;
  replay_mode?: ReplayMode | string;
  selection_bias_note?: string | null;
  summary?: {
    n_days?: number;
    mean_ic?: number | null;
    icir?: number | null;
    cum_excess?: number | null;
    mean_hit?: number | null;
  };
  status?: string;
  created_at?: string | null;
  daily?: ReplayDaily[];
};

type ReplayDaily = {
  trade_date: string;
  ic?: number | null;
  top20_ret?: number | null;
  bench_ret?: number | null;
  hit?: number | null;
  meta?: { factors_available_n?: number; context_coverage?: number | null };
};

function replayModeOf(r: ReplayRun): ReplayMode {
  const m = (r.replay_mode || r.params?.replay_mode || "pit") as ReplayMode;
  if (m === "research" || r.params?.ignore_created_at) return "research";
  if (m === "apriori") return "apriori";
  return "pit";
}

function replayModeLabel(mode: ReplayMode): string {
  switch (mode) {
    case "pit":
      return "PIT";
    case "apriori":
      return "先验";
    case "research":
      return "研究";
    default: {
      const _x: never = mode;
      return _x;
    }
  }
}

function replayModeTitle(mode: ReplayMode): string {
  switch (mode) {
    case "pit":
      return "严格时点回放 · 结果可用于参数采纳";
    case "apriori":
      return "经典/人工因子全期可用 · 策略方向研究（不可用于采纳）";
    case "research":
      return "全因子 · 管道/公式诊断（不可用于采纳，标记污染）";
    default: {
      const _x: never = mode;
      return _x;
    }
  }
}

type RangePreset = "30d" | "90d" | "6m" | "custom";

const RANGE_PRESETS: { id: RangePreset; label: string; days: number }[] = [
  { id: "30d", label: "近30天", days: 30 },
  { id: "90d", label: "近90天", days: 90 },
  { id: "6m", label: "近半年", days: 180 },
];

function rangePresetFor(startYmd: string, endYmd: string): RangePreset {
  const today = cnTodayYmd();
  if (endYmd !== today) return "custom";
  for (const p of RANGE_PRESETS) {
    if (startYmd === cnDaysAgoYmd(p.days)) return p.id;
  }
  return "custom";
}

function rollingMean(xs: (number | null | undefined)[], window: number): (number | null)[] {
  const out: (number | null)[] = [];
  for (let i = 0; i < xs.length; i++) {
    const slice = xs.slice(Math.max(0, i + 1 - window), i + 1).filter((v): v is number => v != null);
    out.push(slice.length ? slice.reduce((a, b) => a + b, 0) / slice.length : null);
  }
  return out;
}

export function PredictionReplayPanel({ onError }: { onError: (e: string | null) => void }) {
  const { tokens } = useThemeTokens();
  const [runs, setRuns] = useState<ReplayRun[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => readStoredPageSize(20));
  const [selected, setSelected] = useState<ReplayRun | null>(null);
  const [abCompare, setAbCompare] = useState<any | null>(null);
  const [loading, setLoading] = useState(false);
  const [start, setStart] = useState("2025-10-01");
  const [end, setEnd] = useState(() => cnTodayYmd());
  const [rangePreset, setRangePreset] = useState<RangePreset>(() =>
    rangePresetFor("2025-10-01", cnTodayYmd()),
  );
  const [ab, setAb] = useState(true);
  const [abMode, setAbMode] = useState<"capital_flow" | "agent">("capital_flow");
  const [factorLimit, setFactorLimit] = useState(80);
  const [replayMode, setReplayMode] = useState<ReplayMode>("pit");
  const [running, setRunning] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [agentDecisions, setAgentDecisions] = useState<any[]>([]);
  const [detailDay, setDetailDay] = useState<string | null>(null);

  const applyRangePreset = useCallback((id: RangePreset) => {
    if (id === "custom") {
      setRangePreset("custom");
      return;
    }
    const preset = RANGE_PRESETS.find((p) => p.id === id);
    if (!preset) return;
    setRangePreset(id);
    setStart(cnDaysAgoYmd(preset.days));
    setEnd(cnTodayYmd());
  }, []);

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
      const res = await fetch(`/api/predictions/replay?${qs}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setRuns(Array.isArray(data.items) ? data.items : []);
      setTotal(Number(data.total ?? data.count ?? 0));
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

  const openRun = async (id: string) => {
    try {
      const res = await fetch(`/api/predictions/replay/${id}`);
      if (!res.ok) throw new Error(await res.text());
      const data = (await res.json()) as ReplayRun;
      setSelected(data);
      setAbCompare(null);
      setAgentDecisions([]);
      setDetailDay(null);
      if (data.ab_group_id) {
        const abRes = await fetch(`/api/predictions/replay/ab/${data.ab_group_id}`);
        if (abRes.ok) setAbCompare(await abRes.json());
      }
      if (data.ab_label === "agent" || data.params?.mode === "agent") {
        const decRes = await fetch(`/api/predictions/replay/${id}/agent-decisions?limit=200`);
        if (decRes.ok) {
          const decData = await decRes.json();
          setAgentDecisions(decData.items || []);
        }
      }
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    }
  };

  const deleteRun = async (id: string) => {
    if (!window.confirm("确认删除该回放记录？若属于 A/B 组，另一臂将解除对比关系。")) return;
    setDeletingId(id);
    try {
      const res = await fetch(`/api/predictions/replay/${encodeURIComponent(id)}`, {
        method: "DELETE",
      });
      if (!res.ok) throw new Error(await res.text());
      if (selected?.id === id) {
        setSelected(null);
        setAbCompare(null);
      }
      await loadList();
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setDeletingId(null);
    }
  };

  const kickOff = async () => {
    setRunning(true);
    try {
      const res = await fetch("/api/predictions/replay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start,
          end,
          ab,
          ab_mode: abMode,
          factor_limit: factorLimit,
          reweight_every: 20,
          replay_mode: replayMode,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      setPage(1);
      await loadList();
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setRunning(false);
    }
  };

  const daily = selected?.daily || [];
  const isAgentAb = abCompare?.compare?.ab_mode === "agent";
  const invalidAb = Boolean(
    !isAgentAb && (abCompare?.compare?.invalid || abCompare?.compare?.factor_diff?.invalid),
  );
  const invalidMsg =
    abCompare?.compare?.invalid_message ||
    abCompare?.compare?.factor_diff?.message ||
    "⚠️ 两臂实际因子集相同（资金流因子未被回放引擎计算），本次对比无效";
  const ics = daily.map((d) => d.ic);
  const icRoll = rollingMean(ics, 20);
  const hitRoll = rollingMean(
    daily.map((d) => d.hit),
    20,
  );
  let cum = 0;
  const excessCum = daily.map((d) => {
    if (d.top20_ret != null && d.bench_ret != null) {
      cum += d.top20_ret - d.bench_ret;
      return cum;
    }
    return null;
  });

  const factorsAvailableSeries = useMemo(() => {
    const fromParams = selected?.params?.factors_available_n_series;
    if (Array.isArray(fromParams) && fromParams.length) {
      return fromParams as { trade_date: string; n: number }[];
    }
    return daily.map((d) => ({
      trade_date: d.trade_date,
      n: d.meta?.factors_available_n ?? 0,
    }));
  }, [daily, selected?.params?.factors_available_n_series]);

  const factorsAvailableOption = useMemo(() => {
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: factorsAvailableSeries.map((d) => d.trade_date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        minInterval: 1,
        axisLabel: { color: tokens.text.muted },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "参与因子数",
          type: "line",
          smooth: true,
          data: factorsAvailableSeries.map((d) => d.n),
          itemStyle: { color: tokens.info },
        },
      ],
    };
  }, [factorsAvailableSeries, tokens]);

  const icOption = useMemo(() => {
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      legend: { data: ["每日IC", "20日均值"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: daily.map((d) => d.trade_date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "每日IC",
          type: "bar",
          data: ics,
          itemStyle: { color: tokens.info },
        },
        {
          name: "20日均值",
          type: "line",
          data: icRoll,
          itemStyle: { color: tokens.accent },
        },
      ],
    };
  }, [daily, ics, icRoll, tokens]);

  const excessOption = useMemo(() => {
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: daily.map((d) => d.trade_date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: {
          color: tokens.text.muted,
          formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
        },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "累计超额(Top20−沪深300)",
          type: "line",
          smooth: true,
          data: excessCum,
          areaStyle: { color: accentAlpha(tokens, 0.12) },
          itemStyle: { color: tokens.accent },
        },
      ],
    };
  }, [daily, excessCum, tokens]);

  const hitOption = useMemo(() => {
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      legend: { data: ["当日命中率", "20日滚动"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: daily.map((d) => d.trade_date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 1,
        axisLabel: {
          color: tokens.text.muted,
          formatter: (v: number) => `${(v * 100).toFixed(0)}%`,
        },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "当日命中率",
          type: "bar",
          data: daily.map((d) => d.hit),
          itemStyle: { color: tokens.warn },
        },
        {
          name: "20日滚动",
          type: "line",
          data: hitRoll,
          itemStyle: { color: tokens.accent },
        },
      ],
    };
  }, [daily, hitRoll, tokens]);

  const abDailyOption = useMemo(() => {
    if (isAgentAb && abCompare?.factor_only?.daily && abCompare?.agent?.daily) {
      const factorD: ReplayDaily[] = abCompare.factor_only.daily;
      const agentD: ReplayDaily[] = abCompare.agent.daily;
      const dates = factorD.map((d) => d.trade_date);
      let cumF = 0;
      let cumA = 0;
      const excessF = factorD.map((d) => {
        if (d.top20_ret != null && d.bench_ret != null) {
          cumF += d.top20_ret - d.bench_ret;
          return cumF;
        }
        return null;
      });
      const excessA = agentD.map((d) => {
        if (d.top20_ret != null && d.bench_ret != null) {
          cumA += d.top20_ret - d.bench_ret;
          return cumA;
        }
        return null;
      });
      return {
        backgroundColor: "transparent",
        grid: { left: 48, right: 16, top: 28, bottom: 28 },
        legend: {
          data: ["纯因子·累计超额", "Agent·累计超额"],
          textStyle: { color: tokens.text.muted, fontSize: 11 },
        },
        tooltip: { trigger: "axis" },
        xAxis: {
          type: "category",
          data: dates,
          axisLabel: { color: tokens.text.muted, fontSize: 10 },
        },
        yAxis: {
          type: "value",
          axisLabel: {
            color: tokens.text.muted,
            formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
          },
          splitLine: { lineStyle: { color: tokens.border.line } },
        },
        series: [
          { name: "纯因子·累计超额", type: "line", data: excessF, itemStyle: { color: tokens.accent } },
          { name: "Agent·累计超额", type: "line", data: excessA, itemStyle: { color: tokens.warn } },
        ],
      };
    }
    if (!abCompare?.full?.daily || !abCompare?.no_capital_flow?.daily) return null;
    const fullD: ReplayDaily[] = abCompare.full.daily;
    const ncfD: ReplayDaily[] = abCompare.no_capital_flow.daily;
    const dates = fullD.map((d) => d.trade_date);
    const roll = (rows: ReplayDaily[]) =>
      rollingMean(
        rows.map((d) => d.ic),
        20,
      );
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      legend: {
        data: ["全量·IC滚动", "无资金流·IC滚动"],
        textStyle: { color: tokens.text.muted, fontSize: 11 },
      },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        { name: "全量·IC滚动", type: "line", data: roll(fullD), itemStyle: { color: tokens.accent } },
        { name: "无资金流·IC滚动", type: "line", data: roll(ncfD), itemStyle: { color: tokens.warn } },
      ],
    };
  }, [abCompare, isAgentAb, tokens]);

  const coverageOption = useMemo(() => {
    if (!isAgentAb || !abCompare?.agent?.daily?.length) return null;
    const rows = abCompare.agent.daily as { trade_date: string; meta?: { context_coverage?: number } }[];
    return {
      backgroundColor: "transparent",
      grid: { left: 44, right: 16, top: 28, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: rows.map((d) => d.trade_date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        min: 0,
        max: 1,
        axisLabel: { color: tokens.text.muted, formatter: (v: number) => `${(v * 100).toFixed(0)}%` },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "证据覆盖度",
          type: "line",
          data: rows.map((d) => d.meta?.context_coverage ?? null),
          itemStyle: { color: tokens.info },
        },
      ],
    };
  }, [abCompare, isAgentAb, tokens]);

  return (
    <div className="space-y-4">
      <Card>
        <div className="flex flex-wrap items-end justify-between gap-3 border-b border-line px-4 py-3">
          <div>
            <p className="text-[13px] font-medium text-ink">历史回放（walk-forward）</p>
            <p className="text-[11px] text-muted">
              防前视：权重窗口 ≤ t-1 · 参数/权重采纳仅接受 PIT 证据
            </p>
          </div>
          <div className="flex flex-wrap items-end gap-2">
            <div className="flex flex-wrap items-center gap-1">
              {RANGE_PRESETS.map((p) => (
                <button
                  key={p.id}
                  type="button"
                  onClick={() => applyRangePreset(p.id)}
                  className={[
                    "rounded-[6px] border px-2 py-1 text-[11px] transition-colors",
                    rangePreset === p.id
                      ? "border-accent bg-elevated text-accent"
                      : "border-line text-muted hover:text-ink",
                  ].join(" ")}
                >
                  {p.label}
                </button>
              ))}
            </div>
            <label className="flex items-center gap-1 text-[11px] text-muted">
              起
              <input
                type="date"
                className="rounded border border-line bg-base px-2 py-1 font-num text-[12px] text-ink"
                value={start}
                max={end || undefined}
                onChange={(e) => {
                  setRangePreset("custom");
                  setStart(e.target.value);
                }}
              />
            </label>
            <label className="flex items-center gap-1 text-[11px] text-muted">
              止
              <input
                type="date"
                className="rounded border border-line bg-base px-2 py-1 font-num text-[12px] text-ink"
                value={end}
                min={start || undefined}
                max={cnTodayYmd()}
                onChange={(e) => {
                  setRangePreset("custom");
                  setEnd(e.target.value);
                }}
              />
            </label>
            <label className="flex items-center gap-1 text-[11px] text-muted">
              <input type="checkbox" checked={ab} onChange={(e) => setAb(e.target.checked)} />
              A/B
            </label>
            {ab ? (
              <select
                className="rounded border border-line bg-base px-2 py-1 text-[12px] text-ink"
                value={abMode}
                onChange={(e) => setAbMode(e.target.value as "capital_flow" | "agent")}
              >
                <option value="capital_flow">资金流消融</option>
                <option value="agent">Agent 判断对比</option>
              </select>
            ) : null}
            <label className="flex items-center gap-1 text-[11px] text-muted">
              factor_limit
              <input
                type="number"
                min={10}
                max={80}
                className="w-14 rounded border border-line bg-base px-1 py-1 font-num text-[12px] text-ink"
                value={factorLimit}
                onChange={(e) => setFactorLimit(Number(e.target.value) || 80)}
              />
            </label>
            <label className="flex flex-col gap-0.5 text-[11px] text-muted">
              <span>回放模式</span>
              <select
                className="min-w-[11rem] rounded border border-line bg-base px-2 py-1 text-[12px] text-ink"
                value={replayMode}
                onChange={(e) => setReplayMode(e.target.value as ReplayMode)}
                title={replayModeTitle(replayMode)}
              >
                <option value="pit">PIT · 严格时点（可采纳）</option>
                <option value="apriori">先验 · 经典/人工全期</option>
                <option value="research">研究 · 全因子诊断</option>
              </select>
              {replayMode !== "pit" ? (
                <span className={replayMode === "research" ? "text-up" : "text-warn"}>
                  {replayModeTitle(replayMode)}
                </span>
              ) : null}
            </label>
            <Button size="sm" disabled={running} onClick={() => void kickOff()}>
              {running ? "回放中…" : "启动回放"}
            </Button>
            <Button size="sm" variant="secondary" disabled={loading} onClick={() => void loadList()}>
              刷新
            </Button>
          </div>
        </div>

        {runs.length === 0 ? (
          <p className="px-4 py-8 text-center text-[12px] text-muted">
            {loading
              ? "加载中…"
              : "暂无回放记录。可用上方按钮，或 uv run python scripts/prediction_replay.py --ab"}
          </p>
        ) : (
          <ul className="max-h-56 divide-y divide-line overflow-auto">
            {runs.map((r) => {
              const mode = replayModeOf(r);
              return (
              <li key={r.id} className="flex items-stretch">
                <button
                  type="button"
                  className={[
                    "min-w-0 flex-1 flex-wrap items-center justify-between gap-2 px-4 py-2.5 text-left hover:bg-elevated/50",
                    "flex",
                    selected?.id === r.id ? "bg-elevated/40" : "",
                  ].join(" ")}
                  onClick={() => void openRun(r.id)}
                >
                  <div className="min-w-0">
                    <span className="font-num text-[12px] text-ink">
                      {r.start_date} → {r.end_date}
                    </span>
                    <Badge tone={mode === "pit" ? "fresh" : mode === "apriori" ? "warn" : "muted"} title={replayModeTitle(mode)}>
                      {replayModeLabel(mode)}
                    </Badge>
                    {r.ab_label ? <Badge tone="info">{r.ab_label}</Badge> : null}
                    {r.contamination_risk || mode === "research" ? (
                      <Badge tone="up" title="含前视污染，仅供调试">
                        前视污染
                      </Badge>
                    ) : null}
                    {mode === "apriori" ? (
                      <Badge tone="warn" title={String(r.selection_bias_note || r.params?.selection_bias_note || "")}>
                        选择偏差
                      </Badge>
                    ) : null}
                    <p className="mt-0.5 text-[11px] text-muted">
                      日数 {r.summary?.n_days ?? "—"} · mean IC{" "}
                      {r.summary?.mean_ic == null ? "—" : Number(r.summary.mean_ic).toFixed(3)} ·
                      ICIR {r.summary?.icir == null ? "—" : Number(r.summary.icir).toFixed(3)} ·
                      累计超额{" "}
                      {r.summary?.cum_excess == null
                        ? "—"
                        : `${(Number(r.summary.cum_excess) * 100).toFixed(2)}%`}
                    </p>
                  </div>
                  <span className="font-num text-[10px] text-muted">{r.id.slice(0, 8)}</span>
                </button>
                <button
                  type="button"
                  className="shrink-0 border-l border-line px-3 text-[11px] text-muted hover:bg-elevated hover:text-up"
                  disabled={deletingId === r.id}
                  title="删除回放"
                  onClick={(e) => {
                    e.stopPropagation();
                    void deleteRun(r.id);
                  }}
                >
                  {deletingId === r.id ? "…" : "删除"}
                </button>
              </li>
            );
            })}
          </ul>
        )}
        <div className="border-t border-line px-3">
          <Pagination
            total={total}
            page={page}
            pageSize={pageSize}
            disabled={loading}
            onPageChange={setPage}
            onPageSizeChange={(n) => {
              setPageSize(n);
              setPage(1);
            }}
          />
        </div>
      </Card>

      {selected ? (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-2 text-[12px] text-muted">
            <span>
              选中 {selected.start_date}→{selected.end_date}
            </span>
            {(() => {
              const mode = replayModeOf(selected);
              return (
                <>
                  <Badge tone={mode === "pit" ? "fresh" : mode === "apriori" ? "warn" : "muted"} title={replayModeTitle(mode)}>
                    {replayModeLabel(mode)}
                  </Badge>
                  {selected.contamination_risk || mode === "research" ? (
                    <Badge tone="up" title="含前视污染，仅供调试">
                      前视污染
                    </Badge>
                  ) : null}
                  {mode === "apriori" ? (
                    <Badge tone="warn" title={String(selected.selection_bias_note || selected.params?.selection_bias_note || "")}>
                      选择偏差
                    </Badge>
                  ) : null}
                </>
              );
            })()}
            {selected.ab_label ? <Badge tone="info">{selected.ab_label}</Badge> : null}
            <span>
              均参与因子{" "}
              <span className="font-num text-ink">
                {selected.params?.factors_available_n_mean == null
                  ? "—"
                  : Number(selected.params.factors_available_n_mean).toFixed(1)}
              </span>
            </span>
            <span>
              mean IC{" "}
              <span className="font-num text-ink">
                {selected.summary?.mean_ic == null ? "—" : Number(selected.summary.mean_ic).toFixed(4)}
              </span>
            </span>
            <span>
              ICIR{" "}
              <span className="font-num text-ink">
                {selected.summary?.icir == null ? "—" : Number(selected.summary.icir).toFixed(4)}
              </span>
            </span>
          </div>
          <div className="grid gap-3 lg:grid-cols-2 xl:grid-cols-4">
            <Card>
              <div className="border-b border-line px-3 py-2 text-[12px] text-muted">每日 IC + 20日均值</div>
              {daily.length === 0 ? (
                <p className="px-3 py-8 text-center text-[12px] text-muted">无日频点</p>
              ) : (
                <ReactECharts option={icOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              )}
            </Card>
            <Card>
              <div className="border-b border-line px-3 py-2 text-[12px] text-muted">
                Top20 vs 沪深300 累计超额
              </div>
              {daily.length === 0 ? (
                <p className="px-3 py-8 text-center text-[12px] text-muted">无日频点</p>
              ) : (
                <ReactECharts option={excessOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              )}
            </Card>
            <Card>
              <div className="border-b border-line px-3 py-2 text-[12px] text-muted">命中率滚动</div>
              {daily.length === 0 ? (
                <p className="px-3 py-8 text-center text-[12px] text-muted">无日频点</p>
              ) : (
                <ReactECharts option={hitOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              )}
            </Card>
            <Card>
              <div className="border-b border-line px-3 py-2 text-[12px] text-muted">每日参与因子数</div>
              {factorsAvailableSeries.length === 0 ? (
                <p className="px-3 py-8 text-center text-[12px] text-muted">无日频点</p>
              ) : (
                <ReactECharts option={factorsAvailableOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              )}
            </Card>
          </div>
        </div>
      ) : null}

      {abCompare?.compare ? (
        <Card>
          <div className="border-b border-line px-4 py-2">
            <p className="text-[13px] font-medium text-ink">
              {isAgentAb ? "A/B 对比（纯因子 vs Agent 判断）" : "A/B 对比（全量 vs 剔除资金流）"}
            </p>
            {(selected?.contamination_risk || abCompare.compare.fallback_days > 0) && isAgentAb ? (
              <p className="mt-2 rounded border border-up/40 bg-up/10 px-3 py-2 text-[12px] text-up">
                {selected?.contamination_risk ? "含前视污染风险 · " : ""}
                Agent fallback 天数 {abCompare.compare.fallback_days ?? 0}（parse 失败日指标为 NULL，未用机械顶替）
              </p>
            ) : null}
            {invalidAb ? (
              <p className="mt-2 rounded border border-up/40 bg-up/10 px-3 py-2 text-[12px] font-medium text-up">
                {invalidMsg}
              </p>
            ) : isAgentAb ? (
              <p className="mt-1 font-num text-[12px] text-muted">
                Δmean IC = {abCompare.compare.mean_ic_delta ?? "—"} · ΔICIR ={" "}
                {abCompare.compare.icir_delta ?? "—"} · Δ累计超额 ={" "}
                {abCompare.compare.cum_excess_delta == null
                  ? "—"
                  : `${(Number(abCompare.compare.cum_excess_delta) * 100).toFixed(2)}%`}
                · 平均证据覆盖{" "}
                {abCompare.compare.context_coverage_mean == null
                  ? "—"
                  : `${(Number(abCompare.compare.context_coverage_mean) * 100).toFixed(0)}%`}
                <span className="ml-2 text-[11px]">（正 delta = Agent 优于纯因子）</span>
              </p>
            ) : (
              <p className="mt-1 font-num text-[12px] text-muted">
                Δmean IC = {abCompare.compare.mean_ic_delta_full_minus_nocf ?? "—"} · ΔICIR ={" "}
                {abCompare.compare.icir_delta ?? "—"} · Δ累计超额 ={" "}
                {abCompare.compare.cum_excess_delta == null
                  ? "—"
                  : `${(Number(abCompare.compare.cum_excess_delta) * 100).toFixed(2)}%`}
                <span className="ml-2 text-[11px]">（正值 = 纳入资金流后更高）</span>
              </p>
            )}
            {!isAgentAb && abCompare.compare.factor_diff?.only_full?.length ? (
              <p className="mt-1 text-[11px] text-muted">
                全量独有面板因子 {abCompare.compare.factor_diff.only_full.length} 个
                {abCompare.full?.params?.cf_estimate_share != null
                  ? ` · 资金流估计口径占比 ${(Number(abCompare.full.params.cf_estimate_share) * 100).toFixed(0)}%`
                  : ""}
              </p>
            ) : null}
          </div>
          {invalidAb ? (
            <p className="px-4 py-6 text-[12px] text-muted">
              对比无效，不展示「无差异」结论。请重新跑 AB（已接入 PG 资金流面板）后再看有效差异。
            </p>
          ) : abDailyOption ? (
            <ReactECharts option={abDailyOption} style={{ height: 240 }} opts={{ renderer: "canvas" }} />
          ) : (
            <p className="px-4 py-6 text-[12px] text-muted">缺少配对日频序列</p>
          )}
          {isAgentAb && coverageOption ? (
            <div className="border-t border-line px-2 pb-2">
              <p className="px-2 py-2 text-[12px] text-muted">Agent 证据覆盖度（有卡片的候选占比）</p>
              <ReactECharts option={coverageOption} style={{ height: 180 }} opts={{ renderer: "canvas" }} />
            </div>
          ) : null}
        </Card>
      ) : null}

      {selected?.ab_label === "agent" && agentDecisions.length > 0 ? (
        <Card>
          <div className="border-b border-line px-4 py-2 text-[13px] font-medium text-ink">
            Agent 每日决策明细
          </div>
          <ul className="max-h-64 divide-y divide-line overflow-auto">
            {agentDecisions.map((d) => (
              <li key={d.id}>
                <button
                  type="button"
                  className="w-full px-4 py-2 text-left hover:bg-elevated/40"
                  onClick={() => setDetailDay(detailDay === d.trade_date ? null : d.trade_date)}
                >
                  <span className="font-num text-[12px] text-ink">{d.trade_date}</span>
                  {d.fallback ? <Badge tone="up">fallback</Badge> : null}
                  <span className="ml-2 text-[11px] text-muted">
                    覆盖 {(d.context_coverage == null ? "—" : `${(Number(d.context_coverage) * 100).toFixed(0)}%`)}
                  </span>
                </button>
                {detailDay === d.trade_date ? (
                  <div className="border-t border-line bg-elevated/20 px-4 py-2 text-[11px] text-muted">
                    <p className="text-ink">
                      多头 {(d.parsed?.long || []).join(", ") || "—"} · 空头{" "}
                      {(d.parsed?.short || []).join(", ") || "—"}
                    </p>
                    {d.parsed?.rationale ? (
                      <pre className="mt-2 max-h-32 overflow-auto whitespace-pre-wrap text-[10px]">
                        {JSON.stringify(d.parsed.rationale, null, 2)}
                      </pre>
                    ) : null}
                    {d.raw_response ? (
                      <pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap text-[10px] opacity-70">
                        {String(d.raw_response).slice(0, 1200)}
                      </pre>
                    ) : null}
                  </div>
                ) : null}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}
    </div>
  );
}
