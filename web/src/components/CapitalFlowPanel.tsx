/**
 * 行情中心 · 资金流向 Tab
 * 可调时间范围 + 区间排行表 + 累计净流入趋势
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import ReactECharts from "echarts-for-react";
import { Badge } from "./ui";
import { useThemeTokens } from "../styles/tokens";

type TrendLatest = {
  trade_date?: string;
  market_net_inflow?: number;
  market_amount?: number;
  external_label?: string | null;
  method?: string;
};

type RankItem = {
  scope_key: string;
  net_inflow: number;
  est_net_inflow?: number;
  amount?: number;
  methods?: string[];
  has_estimate?: boolean;
  method_label?: string;
  inflow_amount_ratio?: number | null;
  caliber_split?: boolean;
};

const CALIBER_SPLIT_TIP =
  "价格大涨但主力口径净流出：常见于借涨停/拉升出货（主力挂单、散户接盘），也可能为主动性口径统计差异，请结合盘口与后续走势判断。";

function fmtYiSigned(v: number): string {
  const yi = v / 1e8;
  const abs = Math.abs(yi);
  const sign = yi > 0 ? "+" : "";
  if (abs >= 100) return `${sign}${yi.toFixed(0)}亿`;
  if (abs >= 1) return `${sign}${yi.toFixed(2)}亿`;
  return `${sign}${(v / 1e4).toFixed(0)}万`;
}

type CumPoint = { trade_date: string; net_inflow: number; cumulative: number };
type CumSeries = { key: string; points: CumPoint[] };

type RotationItem = { scope_key: string; net_inflow: number };
type RotationPair = {
  a: string;
  b: string;
  correlation: number;
  recent_status: string;
  a_recent_net?: number;
  b_recent_net?: number;
};
type RotationCard = {
  from: string;
  to: string;
  from_streak: number;
  to_streak: number;
};

type RangePreset = "1M" | "3M" | "6M" | "1Y" | "custom";

const PRESETS: { id: RangePreset; label: string; days: number }[] = [
  { id: "1M", label: "近1月", days: 30 },
  { id: "3M", label: "近3月", days: 90 },
  { id: "6M", label: "近6月", days: 182 },
  { id: "1Y", label: "近1年", days: 365 },
];

const MAX_TREND_KEYS = 8;
const MARKET_KEY = "ALL";
const ROT_DAY_OPTS = [1, 3, 5, 10] as const;
const INFERENCE_HINT = "配对为统计推断，非账户级资金追踪";

function isoDate(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

function daysAgo(n: number): string {
  const d = new Date();
  d.setDate(d.getDate() - n);
  return isoDate(d);
}

function fmtYi(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  const yi = v / 1e8;
  const abs = Math.abs(yi);
  if (abs >= 100) return `${yi.toFixed(0)}亿`;
  if (abs >= 1) return `${yi.toFixed(2)}亿`;
  return `${(v / 1e4).toFixed(0)}万`;
}

function fmtPct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(1)}%`;
}

function labelTone(label: string | null | undefined): "fresh" | "warn" | "muted" | "down" {
  if (label === "入场") return "fresh";
  if (label === "离场") return "down";
  return "muted";
}

function RankTable({
  title,
  countLabel,
  items,
  loading,
  selected,
  onToggle,
}: {
  title: string;
  countLabel: string;
  items: RankItem[];
  loading?: boolean;
  selected: Set<string>;
  onToggle: (key: string) => void;
}) {
  const sorted = useMemo(
    () => [...items].sort((a, b) => b.net_inflow - a.net_inflow),
    [items],
  );

  return (
    <div className="rounded-[8px] border border-line bg-panel p-4">
      <h3 className="mb-3 text-[14px] font-medium text-ink">
        {title}
        {!loading && sorted.length > 0 ? (
          <span className="ml-2 text-[12px] font-normal text-muted">
            共 {sorted.length} 个{countLabel}
          </span>
        ) : null}
      </h3>
      <p className="mb-2 text-[11px] text-muted">点击行加入累计趋势图（最多 {MAX_TREND_KEYS} 条）</p>
      {loading ? (
        <p className="py-8 text-center text-[13px] text-muted">加载中…</p>
      ) : sorted.length === 0 ? (
        <p className="py-8 text-center text-[13px] text-muted">暂无资金流数据</p>
      ) : (
        <div className="max-h-[480px] overflow-y-auto">
          <table className="w-full text-left text-[12px]">
            <thead className="sticky top-0 bg-panel text-muted">
              <tr className="border-b border-line">
                <th className="py-1.5 pr-2 font-normal">名称</th>
                <th className="py-1.5 pr-2 font-normal text-right">净流入(亿)</th>
                <th className="py-1.5 pr-2 font-normal text-right">成交额(亿)</th>
                <th className="py-1.5 pr-2 font-normal text-right">净流入/成交额</th>
                <th className="py-1.5 font-normal">口径</th>
              </tr>
            </thead>
            <tbody>
              {sorted.map((it) => {
                const active = selected.has(it.scope_key);
                const yi = it.net_inflow / 1e8;
                const split = Boolean(it.caliber_split);
                return (
                  <tr
                    key={it.scope_key}
                    onClick={() => onToggle(it.scope_key)}
                    className={[
                      "cursor-pointer border-b border-line/60 transition-colors",
                      active ? "bg-accent/10" : "hover:bg-elevated/60",
                    ].join(" ")}
                    title={split ? CALIBER_SPLIT_TIP : undefined}
                  >
                    <td className="py-1.5 pr-2 text-ink">{it.scope_key}</td>
                    <td
                      className={[
                        "py-1.5 pr-2 text-right font-num",
                        yi >= 0 ? "text-up" : "text-down",
                      ].join(" ")}
                    >
                      {split && it.est_net_inflow != null ? (
                        <span className="text-[11px] leading-snug">
                          主力 {fmtYiSigned(it.net_inflow)}
                          <span className="text-muted">｜估 {fmtYiSigned(it.est_net_inflow)}</span>
                        </span>
                      ) : (
                        <>
                          {yi >= 0 ? "+" : ""}
                          {yi.toFixed(2)}
                        </>
                      )}
                    </td>
                    <td className="py-1.5 pr-2 text-right font-num text-ink">
                      {((it.amount || 0) / 1e8).toFixed(1)}
                    </td>
                    <td className="py-1.5 pr-2 text-right font-num text-muted">
                      {fmtPct(it.inflow_amount_ratio)}
                    </td>
                    <td className="py-1.5">
                      {split ? (
                        <Badge tone="warn" title={CALIBER_SPLIT_TIP}>
                          口径分歧
                        </Badge>
                      ) : (
                        <Badge tone={it.method_label === "真实" ? "fresh" : "muted"}>
                          {it.method_label || (it.has_estimate ? "估算" : "真实")}
                        </Badge>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

function CumulativeChart({
  items,
  loading,
}: {
  items: CumSeries[];
  loading?: boolean;
}) {
  const { tokens } = useThemeTokens();

  const option = useMemo(() => {
    const palette = [
      tokens.accent,
      tokens.up,
      tokens.down,
      tokens.info,
      tokens.warn,
      tokens.fresh,
      "#8B6CC1",
      "#4A9B8C",
    ];
    const allDates = Array.from(
      new Set(items.flatMap((s) => s.points.map((p) => p.trade_date))),
    ).sort();
    return {
      tooltip: {
        trigger: "axis",
        formatter: (params: { seriesName: string; value: number; axisValue: string }[]) => {
          if (!params?.length) return "";
          const head = params[0].axisValue;
          const lines = params.map(
            (p) => `${p.seriesName}: ${Number(p.value).toFixed(2)} 亿`,
          );
          return `${head}<br/>${lines.join("<br/>")}`;
        },
      },
      legend: {
        type: "scroll",
        textStyle: { color: tokens.text.muted, fontSize: 11 },
        top: 0,
      },
      grid: { left: 56, right: 24, top: 36, bottom: 28 },
      xAxis: {
        type: "category",
        data: allDates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "value",
        name: "累计净流入(亿)",
        nameTextStyle: { color: tokens.text.muted, fontSize: 11 },
        axisLabel: {
          color: tokens.text.muted,
          formatter: (v: number) => `${v}`,
        },
        splitLine: { lineStyle: { color: tokens.border.line, opacity: 0.4 } },
      },
      series: items.map((s, i) => {
        const byDate = new Map(s.points.map((p) => [p.trade_date, p.cumulative / 1e8]));
        return {
          name: s.key === MARKET_KEY ? "全市场" : s.key,
          type: "line",
          showSymbol: false,
          smooth: 0.2,
          lineStyle: { width: s.key === MARKET_KEY ? 2.5 : 1.6 },
          itemStyle: { color: palette[i % palette.length] },
          data: allDates.map((d) => byDate.get(d) ?? null),
          connectNulls: false,
        };
      }),
    };
  }, [items, tokens]);

  return (
    <div className="rounded-[8px] border border-line bg-panel p-4">
      <h3 className="mb-3 text-[14px] font-medium text-ink">累计资金流向趋势</h3>
      {loading ? (
        <p className="py-8 text-center text-[13px] text-muted">加载中…</p>
      ) : items.length === 0 ? (
        <p className="py-8 text-center text-[13px] text-muted">
          从排行表点击行业/板块，或勾选「对比全市场」
        </p>
      ) : (
        <ReactECharts option={option} style={{ height: 320, width: "100%" }} opts={{ renderer: "canvas" }} />
      )}
    </div>
  );
}

function contextTone(label: string): "fresh" | "warn" | "muted" | "down" | "info" {
  if (label === "轮动") return "info";
  if (label === "整体入场") return "fresh";
  if (label === "整体离场") return "down";
  return "muted";
}

function statusTone(status: string): "fresh" | "warn" | "muted" | "down" | "info" {
  if (status === "A出B进" || status === "A进B出") return "info";
  return "muted";
}

function SeesawChart({
  outflow,
  inflow,
  loading,
}: {
  outflow: RotationItem[];
  inflow: RotationItem[];
  loading?: boolean;
}) {
  const { tokens } = useThemeTokens();
  const leftOpt = useMemo(() => {
    const left = [...outflow].sort((a, b) => a.net_inflow - b.net_inflow);
    return {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: { name: string; value: number }[]) => {
          const p = params?.[0];
          if (!p) return "";
          return `${p.name}<br/>净流入 ${Number(p.value).toFixed(2)} 亿`;
        },
      },
      grid: { left: 80, right: 28, top: 4, bottom: 4 },
      xAxis: {
        type: "value",
        max: 0,
        axisLabel: { color: tokens.text.muted, formatter: (v: number) => `${v}` },
        splitLine: { lineStyle: { color: tokens.border.line, opacity: 0.35 } },
      },
      yAxis: {
        type: "category",
        data: left.map((x) => x.scope_key),
        axisLabel: { color: tokens.text.primary, fontSize: 11 },
        axisTick: { show: false },
        axisLine: { show: false },
      },
      series: [
        {
          type: "bar",
          data: left.map((x) => ({
            value: x.net_inflow / 1e8,
            itemStyle: { color: tokens.down },
          })),
          barMaxWidth: 14,
        },
      ],
    };
  }, [outflow, tokens]);

  const rightOpt = useMemo(() => {
    const right = [...inflow].sort((a, b) => a.net_inflow - b.net_inflow);
    return {
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "shadow" },
        formatter: (params: { name: string; value: number }[]) => {
          const p = params?.[0];
          if (!p) return "";
          return `${p.name}<br/>净流入 ${Number(p.value).toFixed(2)} 亿`;
        },
      },
      grid: { left: 80, right: 28, top: 4, bottom: 4 },
      xAxis: {
        type: "value",
        min: 0,
        axisLabel: { color: tokens.text.muted, formatter: (v: number) => `${v}` },
        splitLine: { lineStyle: { color: tokens.border.line, opacity: 0.35 } },
      },
      yAxis: {
        type: "category",
        data: right.map((x) => x.scope_key),
        axisLabel: { color: tokens.text.primary, fontSize: 11 },
        axisTick: { show: false },
        axisLine: { show: false },
      },
      series: [
        {
          type: "bar",
          data: right.map((x) => ({
            value: x.net_inflow / 1e8,
            itemStyle: { color: tokens.up },
          })),
          barMaxWidth: 14,
        },
      ],
    };
  }, [inflow, tokens]);

  const h = Math.max(180, Math.max(outflow.length, inflow.length) * 28 + 24);

  return (
    <div className="rounded-[8px] border border-line bg-panel p-4">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-[14px] font-medium text-ink">跷跷板对照</h3>
        <div className="flex gap-3 text-[11px]">
          <span className="text-down">流出 Top5</span>
          <span className="text-up">流入 Top5</span>
        </div>
      </div>
      {loading ? (
        <p className="py-8 text-center text-[13px] text-muted">加载中…</p>
      ) : outflow.length + inflow.length === 0 ? (
        <p className="py-8 text-center text-[13px] text-muted">暂无轮动对照数据</p>
      ) : (
        <div className="grid gap-3 md:grid-cols-2">
          <ReactECharts option={leftOpt} style={{ height: h, width: "100%" }} opts={{ renderer: "canvas" }} />
          <ReactECharts option={rightOpt} style={{ height: h, width: "100%" }} opts={{ renderer: "canvas" }} />
        </div>
      )}
    </div>
  );
}

function RotationBlock() {
  const [days, setDays] = useState<(typeof ROT_DAY_OPTS)[number]>(5);
  const [snapshot, setSnapshot] = useState<{
    context_label?: string;
    external_label?: string;
    top_inflow?: RotationItem[];
    top_outflow?: RotationItem[];
    inference_note?: string;
  } | null>(null);
  const [pairs, setPairs] = useState<RotationPair[]>([]);
  const [rotating, setRotating] = useState<RotationCard[]>([]);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    setErr(null);
    try {
      const [sRes, pRes, stRes] = await Promise.all([
        fetch(`/api/capital/rotation?mode=snapshot&days=${days}`),
        fetch(`/api/capital/rotation?mode=pairs&days=60&top_n=5`),
        fetch(`/api/capital/rotation?mode=streaks`),
      ]);
      const sData = await sRes.json();
      const pData = await pRes.json();
      const stData = await stRes.json();
      if (!sRes.ok) throw new Error(sData.detail || sData.error || "snapshot failed");
      if (!pRes.ok) throw new Error(pData.detail || pData.error || "pairs failed");
      if (!stRes.ok) throw new Error(stData.detail || stData.error || "streaks failed");
      setSnapshot(sData);
      setPairs((pData.pairs || []) as RotationPair[]);
      setRotating((stData.rotating || []) as RotationCard[]);
    } catch (e) {
      setErr(String(e));
    } finally {
      setLoading(false);
    }
  }, [days]);

  useEffect(() => {
    void load();
  }, [load]);

  const ctx = snapshot?.context_label || "—";

  return (
    <div className="space-y-3 rounded-[8px] border border-line bg-panel/40 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="text-[15px] font-medium text-ink">板块轮动</h2>
        <Badge tone={contextTone(ctx)}>{ctx}</Badge>
        {snapshot?.external_label ? (
          <Badge tone={labelTone(snapshot.external_label)}>
            场外·{snapshot.external_label}
          </Badge>
        ) : null}
        <div className="ml-auto flex gap-1">
          {ROT_DAY_OPTS.map((d) => (
            <button
              key={d}
              type="button"
              onClick={() => setDays(d)}
              className={[
                "rounded px-2 py-0.5 text-[11px]",
                days === d
                  ? "bg-accent/20 text-accent"
                  : "text-muted hover:bg-elevated hover:text-ink",
              ].join(" ")}
            >
              {d}日
            </button>
          ))}
        </div>
      </div>
      <p className="text-[12px] text-muted">{INFERENCE_HINT}</p>
      {err ? (
        <p className="rounded-[8px] border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-warn">
          {err}
        </p>
      ) : null}

      <SeesawChart
        outflow={snapshot?.top_outflow || []}
        inflow={snapshot?.top_inflow || []}
        loading={loading}
      />

      <div className="grid gap-4 xl:grid-cols-2">
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <h3 className="mb-2 text-[14px] font-medium text-ink">跷跷板对（60日相关）</h3>
          {loading ? (
            <p className="py-6 text-center text-[13px] text-muted">加载中…</p>
          ) : pairs.length === 0 ? (
            <p className="py-6 text-center text-[13px] text-muted">暂无显著负相关配对</p>
          ) : (
            <ul className="space-y-2">
              {pairs.map((p) => (
                <li
                  key={`${p.a}-${p.b}`}
                  className="flex flex-wrap items-center justify-between gap-2 rounded border border-line/60 px-2.5 py-2 text-[12px]"
                >
                  <span className="text-ink">
                    {p.a} <span className="text-muted">↔</span> {p.b}
                  </span>
                  <span className="font-num text-muted">r={p.correlation.toFixed(2)}</span>
                  <Badge tone={statusTone(p.recent_status)}>{p.recent_status}</Badge>
                </li>
              ))}
            </ul>
          )}
        </div>

        <div className="rounded-[8px] border border-line bg-panel p-4">
          <h3 className="mb-2 text-[14px] font-medium text-ink">进行中的轮动</h3>
          {loading ? (
            <p className="py-6 text-center text-[13px] text-muted">加载中…</p>
          ) : rotating.length === 0 ? (
            <p className="py-6 text-center text-[13px] text-muted">暂无连续≥3日流出→流入配对</p>
          ) : (
            <div className="grid gap-2 sm:grid-cols-2">
              {rotating.slice(0, 12).map((r) => (
                <div
                  key={`${r.from}-${r.to}`}
                  className="rounded border border-line/60 bg-elevated/40 px-3 py-2 text-[12px]"
                >
                  <div className="flex items-center gap-1.5 text-ink">
                    <span className="text-down">{r.from}</span>
                    <span className="text-muted">→</span>
                    <span className="text-up">{r.to}</span>
                  </div>
                  <div className="mt-1 text-[11px] text-muted">
                    流出连续 {r.from_streak} 日 · 流入连续 {r.to_streak} 日
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

export function CapitalFlowPanel() {
  const [preset, setPreset] = useState<RangePreset>("3M");
  const [start, setStart] = useState(() => daysAgo(90));
  const [end, setEnd] = useState(() => isoDate(new Date()));

  const [trend, setTrend] = useState<{
    latest?: TrendLatest | null;
    has_estimate?: boolean;
    estimate_ratio?: number;
    data_asof?: string | null;
    real_since?: string | null;
  } | null>(null);
  const [indItems, setIndItems] = useState<RankItem[]>([]);
  const [boardItems, setBoardItems] = useState<RankItem[]>([]);
  const [indLoading, setIndLoading] = useState(false);
  const [boardLoading, setBoardLoading] = useState(false);
  const [estimateRatio, setEstimateRatio] = useState(0);
  const [realSince, setRealSince] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const [trendKeys, setTrendKeys] = useState<{
    scope: "industry" | "board";
    keys: string[];
  }>({ scope: "industry", keys: [] });
  const [includeMarket, setIncludeMarket] = useState(true);
  const [cumItems, setCumItems] = useState<CumSeries[]>([]);
  const [cumLoading, setCumLoading] = useState(false);

  const applyPreset = useCallback((id: RangePreset) => {
    setPreset(id);
    if (id === "custom") return;
    const p = PRESETS.find((x) => x.id === id);
    if (!p) return;
    setStart(daysAgo(p.days));
    setEnd(isoDate(new Date()));
  }, []);

  const loadTrend = useCallback(async () => {
    try {
      const r = await fetch("/api/capital/market-trend?days=20");
      const data = await r.json();
      setTrend(data);
      if (typeof data.estimate_ratio === "number") setEstimateRatio(data.estimate_ratio);
      if (data.real_since) setRealSince(data.real_since);
    } catch (e) {
      setError(String(e));
    }
  }, []);

  const loadRank = useCallback(
    async (scope: "industry" | "board") => {
      const setLoading = scope === "industry" ? setIndLoading : setBoardLoading;
      const setItems = scope === "industry" ? setIndItems : setBoardItems;
      setLoading(true);
      try {
        const qs = new URLSearchParams({
          scope,
          start,
          end,
          top_n: "2000",
        });
        const r = await fetch(`/api/capital/rank?${qs}`);
        const data = await r.json();
        if (!r.ok) throw new Error(data.detail || data.error || "rank failed");
        const top = (data.top || data.items || []) as RankItem[];
        const bottom = (data.bottom || []) as RankItem[];
        const seen = new Set<string>();
        const merged: RankItem[] = [];
        for (const it of [...top, ...bottom]) {
          if (seen.has(it.scope_key)) continue;
          seen.add(it.scope_key);
          merged.push(it);
        }
        setItems(merged);
        if (typeof data.estimate_ratio === "number") setEstimateRatio(data.estimate_ratio);
        if (data.real_since) setRealSince(data.real_since);
      } catch (e) {
        setError(String(e));
      } finally {
        setLoading(false);
      }
    },
    [start, end],
  );

  const loadCumulative = useCallback(async () => {
    const keys = trendKeys.keys;
    const cumScope = trendKeys.scope;
    if (keys.length === 0 && !includeMarket) {
      setCumItems([]);
      return;
    }
    setCumLoading(true);
    try {
      const parts: CumSeries[] = [];
      if (keys.length > 0) {
        const qs = new URLSearchParams({
          scope: cumScope,
          keys: keys.join(","),
          start,
          end,
        });
        const r = await fetch(`/api/capital/cumulative?${qs}`);
        const data = await r.json();
        if (!r.ok) throw new Error(data.detail || data.error || "cumulative failed");
        parts.push(...((data.items || []) as CumSeries[]));
        if (typeof data.estimate_ratio === "number") setEstimateRatio(data.estimate_ratio);
        if (data.real_since) setRealSince(data.real_since);
      }
      if (includeMarket) {
        const qs = new URLSearchParams({
          scope: "market",
          keys: MARKET_KEY,
          start,
          end,
        });
        const r = await fetch(`/api/capital/cumulative?${qs}`);
        const data = await r.json();
        if (r.ok && data.items?.[0]) parts.push(data.items[0] as CumSeries);
      }
      setCumItems(parts);
    } catch (e) {
      setError(String(e));
    } finally {
      setCumLoading(false);
    }
  }, [trendKeys, includeMarket, start, end]);

  useEffect(() => {
    void loadTrend();
  }, [loadTrend]);

  useEffect(() => {
    void loadRank("industry");
    void loadRank("board");
  }, [loadRank]);

  useEffect(() => {
    void loadCumulative();
  }, [loadCumulative]);

  const toggleKey = useCallback((key: string, scope: "industry" | "board") => {
    setTrendKeys((prev) => {
      if (prev.scope !== scope) return { scope, keys: [key] };
      if (prev.keys.includes(key)) {
        return { scope, keys: prev.keys.filter((k) => k !== key) };
      }
      if (prev.keys.length >= MAX_TREND_KEYS) return prev;
      return { scope, keys: [...prev.keys, key] };
    });
  }, []);

  const selectedSet = useMemo(() => new Set(trendKeys.keys), [trendKeys.keys]);
  const cumScope = trendKeys.scope;
  const latest = trend?.latest;
  const label = latest?.external_label || "观望";
  const showEstimateBadge = estimateRatio > 0.5;
  const showRealHint = Boolean(realSince && start < realSince);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center gap-2">
        {PRESETS.map((p) => (
          <button
            key={p.id}
            type="button"
            onClick={() => applyPreset(p.id)}
            className={[
              "rounded px-2.5 py-1 text-[12px]",
              preset === p.id
                ? "bg-accent/20 text-accent"
                : "text-muted hover:bg-elevated hover:text-ink",
            ].join(" ")}
          >
            {p.label}
          </button>
        ))}
        <button
          type="button"
          onClick={() => setPreset("custom")}
          className={[
            "rounded px-2.5 py-1 text-[12px]",
            preset === "custom"
              ? "bg-accent/20 text-accent"
              : "text-muted hover:bg-elevated hover:text-ink",
          ].join(" ")}
        >
          自定义
        </button>
        <div className="flex items-center gap-1.5 text-[12px] text-muted">
          <input
            type="date"
            value={start}
            onChange={(e) => {
              setPreset("custom");
              setStart(e.target.value);
            }}
            className="rounded border border-line bg-elevated px-2 py-1 text-ink"
          />
          <span>—</span>
          <input
            type="date"
            value={end}
            onChange={(e) => {
              setPreset("custom");
              setEnd(e.target.value);
            }}
            className="rounded border border-line bg-elevated px-2 py-1 text-ink"
          />
        </div>
        <label className="ml-auto flex items-center gap-1.5 text-[12px] text-muted">
          <input
            type="checkbox"
            checked={includeMarket}
            onChange={(e) => setIncludeMarket(e.target.checked)}
          />
          对比全市场
        </label>
      </div>

      <div className="flex flex-wrap gap-2">
        {showEstimateBadge ? (
          <Badge tone="muted">该区间主要为量价估算口径</Badge>
        ) : null}
        {showRealHint && realSince ? (
          <Badge tone="info">
            真实资金流自 {realSince} 起逐日积累，此前为估算
          </Badge>
        ) : null}
        {estimateRatio > 0 && estimateRatio <= 0.5 ? (
          <Badge tone="muted">估算行占比 {(estimateRatio * 100).toFixed(0)}%</Badge>
        ) : null}
      </div>

      {error ? (
        <p className="rounded-[8px] border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-warn">
          {error}
        </p>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-3">
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <div className="text-[12px] text-muted">今日场内净流入</div>
          <div
            className={[
              "mt-1 font-num text-[22px] font-semibold",
              (latest?.market_net_inflow || 0) >= 0 ? "text-up" : "text-down",
            ].join(" ")}
          >
            {fmtYi(latest?.market_net_inflow)}
          </div>
          <div className="mt-1 text-[11px] text-muted">
            截至 {latest?.trade_date || trend?.data_asof || "—"}
          </div>
        </div>
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <div className="text-[12px] text-muted">两市成交额</div>
          <div className="mt-1 font-num text-[22px] font-semibold text-ink">
            {fmtYi(latest?.market_amount)}
          </div>
          <div className="mt-1 text-[11px] text-muted">个股成交额合计</div>
        </div>
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <div className="text-[12px] text-muted">场外推断</div>
          <div className="mt-2">
            <Badge tone={labelTone(label)}>{label}</Badge>
          </div>
          <div className="mt-2 text-[11px] text-muted">
            入场=净流入且放量 · 离场=净流出且缩量 · 其余观望
          </div>
        </div>
      </div>

      <CumulativeChart items={cumItems} loading={cumLoading} />

      <RotationBlock />

      <div className="grid gap-4 xl:grid-cols-2">
        <RankTable
          title="行业资金流排行"
          countLabel="行业"
          items={indItems}
          loading={indLoading}
          selected={cumScope === "industry" ? selectedSet : new Set()}
          onToggle={(k) => toggleKey(k, "industry")}
        />
        <RankTable
          title="板块/标签资金流排行"
          countLabel="板块"
          items={boardItems}
          loading={boardLoading}
          selected={cumScope === "board" ? selectedSet : new Set()}
          onToggle={(k) => toggleKey(k, "board")}
        />
      </div>
    </div>
  );
}
