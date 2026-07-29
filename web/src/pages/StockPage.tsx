/**
 * Stock panorama — /stock/:symbol
 * Aggregates quote, kline+MA, MACD/KDJ/BOLL, financials, cards, cases, graph, news.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import { MinuteChart } from "../components/charts/MinuteChart";
import {
  Badge,
  Button,
  Card,
  CardHeader,
  DemoDataBanner,
} from "../components/ui";
import { CapitalFlowMiniCard } from "../components/CapitalFlowMiniCard";
import { TagAssignPicker, type TagPickOption } from "../components/TagAssignPicker";
import { SupplyChainCard } from "./stock/SupplyChainCard";
import { BusinessSegmentsCard } from "./stock/BusinessSegmentsCard";
import { formatDataAsOf, formatCnDate, formatCnDateTime, cnTodayYmd, cnDaysAgoYmd } from "../lib/dataAsOf";
import { accentAlpha, useThemeTokens } from "../styles/tokens";

type Block<T = Record<string, unknown>> = {
  ok?: boolean;
  error?: string | null;
  data?: T | null;
  summary?: string | null;
  source?: string;
  data_asof?: string | null;
  items?: unknown[];
  nodes?: unknown[];
  edges?: unknown[];
  unavailable_hint?: string | null;
};

type Overview = {
  symbol: string;
  name?: string | null;
  quote: Block;
  classification?: {
    industry?: string | null;
    boards?: { id: string; name: string; type: string }[];
    tags?: { id: string; name: string; color?: string | null; reason?: string | null }[];
  };
  kline: Block & {
    indicators?: {
      ok?: boolean;
      dates?: string[];
      macd?: { dif: number[]; dea: number[]; hist: number[]; latest?: Record<string, number> };
      kdj?: {
        k: (number | null)[];
        d: (number | null)[];
        j: (number | null)[];
        latest?: Record<string, number | null>;
      };
      bollinger?: {
        mid: (number | null)[];
        upper: (number | null)[];
        lower: (number | null)[];
        latest?: Record<string, number | null>;
      };
      source?: string;
      data_asof?: string;
    };
  };
  indicators: {
    ok?: boolean;
    series?: Overview["kline"]["indicators"];
    macd_point?: Block;
    kdj_point?: Block;
    bollinger_point?: Block;
    unavailable_hint?: string | null;
  };
  financials: Block;
  cards: Block;
  cases: Block;
  graph: Block;
  news: Block;
  announcements?: Block;
  disclosure_schedule?: Block;
  supply_chain?: {
    ok?: boolean;
    error?: string | null;
    items?: Array<Record<string, unknown>>;
    source?: string;
    data_asof?: string;
  };
  business_segments?: {
    ok?: boolean;
    error?: string | null;
    report_period?: string | null;
    items?: Array<Record<string, unknown>>;
    source?: string | null;
    updated_at?: string | null;
    production_note?: string | null;
    data_asof?: string;
  };
};

function Prov({
  value,
  source,
  asof,
  className = "",
  tone,
}: {
  value: ReactNode;
  source?: string | null;
  asof?: string | null;
  className?: string;
  tone?: string;
}) {
  const title = [source ? `来源 ${source}` : null, asof ? formatDataAsOf(asof) : null]
    .filter(Boolean)
    .join(" · ");
  return (
    <span className={className} title={title || undefined}>
      <span className={tone}>{value}</span>
    </span>
  );
}

function sourceLabel(src?: string | null): string | null {
  if (!src) return null;
  const s = src.toLowerCase();
  if (s.includes("timeout")) return "超时";
  if (s.includes("qlib") || s.includes("local")) return "qlib本地";
  if (s.includes("tencent") || s.includes("gtimg") || s.includes("kline.tx") || s.includes(".tx")) {
    return "腾讯";
  }
  if (s.includes("sina") || s.includes("hq.sina")) return "新浪";
  if (s.includes("ths")) return "同花顺";
  if (
    s.includes("eastmoney") ||
    s.includes("spot_em") ||
    s.includes("news.em") ||
    s.includes("quote.em") ||
    s.includes("kline.em") ||
    s.includes("financials.em") ||
    s.includes(".em")
  ) {
    return "东财";
  }
  if (s.includes("snapshot")) return "快照";
  return null;
}

function SourceBadge({ source }: { source?: string | null }) {
  const label = sourceLabel(source);
  if (!label) return null;
  const tone =
    label === "东财" ? "info" : label === "新浪" || label === "腾讯" ? "warn" : "muted";
  return (
    <Badge tone={tone} title={source || undefined}>
      来源·{label}
    </Badge>
  );
}

function EmptyBlock({ hint }: { hint?: string | null }) {
  const raw = (hint || "").trim();
  const friendly =
    !raw
      ? "暂无数据"
      : /HTTPSConnectionPool|ProxyError|Max retries|timeout|网络|RemoteDisconnected/i.test(raw)
        ? `数据源暂不可用：${raw.slice(0, 140)}`
        : raw.includes("暂不可用")
          ? raw
          : raw.length > 120
            ? `${raw.slice(0, 120)}…`
            : raw;
  return (
    <p className="px-4 py-8 text-center text-[13px] text-muted">{friendly}</p>
  );
}

function fmt(v: number | null | undefined, d = 2): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toFixed(d);
}

function fmtYi(v: number | null | undefined): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return `${(Number(v) / 1e8).toFixed(2)}亿`;
}

function fmtVol(v: number | null | undefined): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  if (n >= 1e8) return `${(n / 1e8).toFixed(2)}亿`;
  if (n >= 1e4) return `${(n / 1e4).toFixed(2)}万`;
  return n.toFixed(0);
}

type FieldMeta = {
  value?: unknown;
  source?: string;
  data_asof?: string | null;
  missing?: boolean;
  missing_reason?: string | null;
};

function MetricCell({
  label,
  value,
  field,
  fallbackSource,
  fallbackAsof,
  tone,
}: {
  label: string;
  value: string;
  field?: FieldMeta | null;
  fallbackSource?: string | null;
  fallbackAsof?: string | null;
  tone?: string;
}) {
  const missing = field?.missing || value === "—";
  const title = missing
    ? field?.missing_reason || "当前数据源未提供该字段"
    : [field?.source || fallbackSource, field?.data_asof || fallbackAsof]
        .filter(Boolean)
        .map((x) => (String(x).includes("T") ? formatDataAsOf(String(x)) : `来源 ${x}`))
        .join(" · ");
  return (
    <div className="min-w-0" title={title}>
      <p className="text-[11px] text-muted">{label}</p>
      <p className={`font-num text-[14px] tabular-nums ${tone || "text-ink"} ${missing ? "text-muted" : ""}`}>
        {value}
      </p>
    </div>
  );
}

function OrderBook({
  bidAsk,
  last,
  weibi,
  source,
  asof,
}: {
  bidAsk?: { bids?: { price: number; volume: number }[]; asks?: { price: number; volume: number }[] } | null;
  last?: number | null;
  weibi?: number | null;
  source?: string | null;
  asof?: string | null;
}) {
  const asks = [...(bidAsk?.asks || [])].slice(0, 5).reverse();
  const bids = (bidAsk?.bids || []).slice(0, 5);
  const maxVol = Math.max(
    1,
    ...asks.map((x) => x.volume || 0),
    ...bids.map((x) => x.volume || 0),
  );
  if (!asks.length && !bids.length) {
    return (
      <div className="rounded-[8px] border border-line bg-panel p-3" title="五档盘口：当前源未返回买卖队列">
        <p className="text-[12px] font-semibold text-muted">五档盘口</p>
        <p className="mt-6 text-center text-[13px] text-muted">—</p>
        <p className="mt-2 text-center text-[11px] text-muted">当前源未提供盘口</p>
      </div>
    );
  }
  const wb = weibi ?? 0;
  return (
    <div className="rounded-[8px] border border-line bg-panel p-3" title={[source, asof].filter(Boolean).join(" · ")}>
      <div className="mb-2 flex items-center justify-between">
        <p className="text-[12px] font-semibold text-muted">五档盘口</p>
        <span className={`font-num text-[11px] ${wb >= 0 ? "text-up" : "text-down"}`}>
          委比 {weibi == null ? "—" : `${wb.toFixed(2)}%`}
        </span>
      </div>
      <ul className="space-y-1 text-[12px]">
        {asks.map((a, i) => (
          <li key={`a${i}`} className="relative flex justify-between gap-2">
            <span className="text-muted">卖{asks.length - i}</span>
            <span className="font-num text-down">{fmt(a.price)}</span>
            <span className="font-num w-14 text-right text-muted">{fmtVol(a.volume)}</span>
            <span
              className="absolute inset-y-0 right-0 bg-down/10"
              style={{ width: `${Math.min(100, ((a.volume || 0) / maxVol) * 100)}%` }}
            />
          </li>
        ))}
        <li className="border-y border-line py-1 text-center font-num text-[15px] text-ink">
          {fmt(last)}
        </li>
        {bids.map((b, i) => (
          <li key={`b${i}`} className="relative flex justify-between gap-2">
            <span className="text-muted">买{i + 1}</span>
            <span className="font-num text-up">{fmt(b.price)}</span>
            <span className="font-num w-14 text-right text-muted">{fmtVol(b.volume)}</span>
            <span
              className="absolute inset-y-0 right-0 bg-up/10"
              style={{ width: `${Math.min(100, ((b.volume || 0) / maxVol) * 100)}%` }}
            />
          </li>
        ))}
      </ul>
      <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-elevated">
        <div
          className="h-full bg-up"
          style={{ width: `${Math.max(0, Math.min(100, 50 + wb / 2))}%` }}
        />
      </div>
    </div>
  );
}

const PERIODS: { id: string; label: string }[] = [
  { id: "minute", label: "分时" },
  { id: "minute5d", label: "五日" },
  { id: "m30", label: "30分" },
  { id: "m60", label: "60分" },
  { id: "day", label: "日K" },
  { id: "week", label: "周K" },
  { id: "month", label: "月K" },
  { id: "quarter", label: "季K" },
  { id: "year", label: "年K" },
];

function todayYmd(): string {
  return cnTodayYmd();
}

function daysAgoYmd(n: number): string {
  return cnDaysAgoYmd(n);
}

function rollingMa(closes: number[], n: number): (number | null)[] {
  return closes.map((_, i) => {
    if (i + 1 < n) return null;
    let s = 0;
    for (let j = i + 1 - n; j <= i; j++) s += closes[j];
    return s / n;
  });
}

type HistMinuteBar = {
  date: string;
  time?: string | null;
  open: number;
  high: number;
  low: number;
  close: number;
  volume: number;
  amount?: number | null;
  avg?: number | null;
};

function mapStoredBars(
  raw: Array<{
    ts: string;
    open: number;
    high: number;
    low: number;
    close: number;
    volume: number;
    amount?: number | null;
  }>,
): HistMinuteBar[] {
  return raw.map((b) => {
    const ts = String(b.ts || "");
    const date = ts.length >= 19 ? ts.slice(0, 19) : ts;
    const time = ts.length >= 16 ? ts.slice(11, 16) : null;
    return {
      date,
      time,
      open: Number(b.open),
      high: Number(b.high),
      low: Number(b.low),
      close: Number(b.close),
      volume: Number(b.volume),
      amount: b.amount == null ? null : Number(b.amount),
    };
  });
}

export function StockPage() {
  const { symbol: raw = "" } = useParams();
  const symbol = raw;
  const navigate = useNavigate();
  const { tokens, themeId } = useThemeTokens();
  const [ov, setOv] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [klineSource, setKlineSource] = useState<"live" | "qlib">("live");
  const [klinePeriod, setKlinePeriod] = useState("day");
  const [inWatchlist, setInWatchlist] = useState(false);
  const [watchBusy, setWatchBusy] = useState(false);
  const [minuteDate, setMinuteDate] = useState(todayYmd);
  const [mRangeStart, setMRangeStart] = useState(() => daysAgoYmd(7));
  const [mRangeEnd, setMRangeEnd] = useState(todayYmd);
  const [histBars, setHistBars] = useState<HistMinuteBar[]>([]);
  const [histMeta, setHistMeta] = useState<{
    count: number;
    sources: string[];
    periods_covered_days?: number;
  } | null>(null);
  const [histLoading, setHistLoading] = useState(false);
  const [coverage, setCoverage] = useState<{
    periods?: Record<
      string,
      { count: number; min_date?: string | null; max_date?: string | null }
    >;
    note_5m?: string;
  } | null>(null);
  const [tagOpts, setTagOpts] = useState<TagPickOption[]>([]);
  const [tagPickerOpen, setTagPickerOpen] = useState(false);
  const [tagBusy, setTagBusy] = useState(false);

  const bareCode = (ov?.symbol || symbol).replace(/\D/g, "").slice(-6).padStart(6, "0");

  const loadWatchStatus = useCallback(async () => {
    const code = (symbol || "").replace(/\D/g, "").slice(-6);
    if (!code) {
      setInWatchlist(false);
      return;
    }
    try {
      const res = await fetch("/api/memory/working");
      if (!res.ok) return;
      const data = await res.json();
      const rows = (data.watchlist || []) as Array<{ symbol?: string }>;
      const hit = rows.some(
        (r) => String(r.symbol || "").replace(/\D/g, "").slice(-6).padStart(6, "0") === code.padStart(6, "0"),
      );
      setInWatchlist(hit);
    } catch {
      /* ignore */
    }
  }, [symbol]);

  const load = useCallback(async () => {
    if (!symbol) return;
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({
        kline_source: klineSource,
        kline_period: klinePeriod,
        sections: "full",
      });
      const res = await fetch(
        `/api/stocks/${encodeURIComponent(symbol)}/overview?${qs.toString()}`,
      );
      if (!res.ok) throw new Error(await res.text());
      setOv(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [symbol, klineSource, klinePeriod]);

  // Full panorama only when symbol changes (period/source handled by loadKline)
  useEffect(() => {
    void load();
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional: symbol-only full reload
  }, [symbol]);

  const loadKline = useCallback(async () => {
    if (!symbol) return;
    if (klinePeriod === "m30" || klinePeriod === "m60") return;
    if (klinePeriod === "minute" && minuteDate !== todayYmd()) return;
    try {
      const qs = new URLSearchParams({
        kline_source: klineSource,
        kline_period: klinePeriod,
        sections: "kline",
      });
      const res = await fetch(
        `/api/stocks/${encodeURIComponent(symbol)}/overview?${qs.toString()}`,
      );
      if (!res.ok) return;
      const data = (await res.json()) as Partial<Overview>;
      setOv((prev) =>
        prev
          ? {
              ...prev,
              kline: data.kline ?? prev.kline,
              indicators: data.indicators ?? prev.indicators,
            }
          : prev,
      );
    } catch {
      /* soft-fail: keep previous chart */
    }
  }, [symbol, klineSource, klinePeriod, minuteDate]);

  const loadCoverage = useCallback(async () => {
    const code = (symbol || "").replace(/\D/g, "").slice(-6);
    if (!code) return;
    try {
      const res = await fetch(`/api/stocks/${encodeURIComponent(code)}/minute-bars/coverage`);
      if (!res.ok) return;
      setCoverage(await res.json());
    } catch {
      /* ignore */
    }
  }, [symbol]);

  const loadTagOpts = useCallback(async () => {
    try {
      const res = await fetch("/api/tags");
      if (!res.ok) return;
      const data = await res.json();
      setTagOpts(Array.isArray(data.items) ? data.items : []);
    } catch {
      /* ignore */
    }
  }, []);

  const loadHistMinuteBars = useCallback(async () => {
    const code = (symbol || "").replace(/\D/g, "").slice(-6).padStart(6, "0");
    if (!code) return;
    const isM30 = klinePeriod === "m30";
    const isM60 = klinePeriod === "m60";
    const isHist5 = klinePeriod === "minute" && minuteDate !== todayYmd();
    if (!isM30 && !isM60 && !isHist5) {
      setHistBars([]);
      setHistMeta(null);
      return;
    }
    const period = isM30 ? "30" : isM60 ? "60" : "5";
    const start = isHist5 ? minuteDate : mRangeStart;
    const end = isHist5 ? minuteDate : mRangeEnd;
    setHistLoading(true);
    try {
      const qs = new URLSearchParams({
        period,
        start,
        end,
        limit: isHist5 ? "500" : "5000",
      });
      const res = await fetch(
        `/api/stocks/${encodeURIComponent(code)}/minute-bars?${qs.toString()}`,
      );
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const raw = Array.isArray(data.bars) ? data.bars : [];
      setHistBars(mapStoredBars(raw));
      setHistMeta({
        count: Number(data.meta?.count ?? raw.length),
        sources: Array.isArray(data.meta?.sources) ? data.meta.sources : [],
        periods_covered_days: data.meta?.periods_covered_days,
      });
    } catch (e) {
      setHistBars([]);
      setHistMeta({ count: 0, sources: [] });
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setHistLoading(false);
    }
  }, [symbol, klinePeriod, minuteDate, mRangeStart, mRangeEnd]);

  const klineSkipFirst = useRef(true);
  useEffect(() => {
    klineSkipFirst.current = true;
  }, [symbol]);
  useEffect(() => {
    if (klineSkipFirst.current) {
      klineSkipFirst.current = false;
      return;
    }
    void loadKline();
  }, [loadKline]);

  useEffect(() => {
    void loadWatchStatus();
  }, [loadWatchStatus]);

  useEffect(() => {
    void loadCoverage();
  }, [loadCoverage]);

  useEffect(() => {
    void loadTagOpts();
  }, [loadTagOpts]);

  useEffect(() => {
    void loadHistMinuteBars();
  }, [loadHistMinuteBars]);

  const q = (ov?.quote?.data || {}) as Record<string, unknown>;
  const fields = (q.fields || {}) as Record<string, FieldMeta>;
  const name = ov?.name || (q.name as string) || "";
  const last = q.last as number | undefined;
  const chg = q.change_pct as number | undefined;
  const up = (chg ?? 0) >= 0;
  const qSrc = ov?.quote?.source;
  const qAsOf = ov?.quote?.data_asof;
  const demo = Boolean(qSrc?.startsWith("alphaflow.demo"));
  const board = String(q.board || "");
  const bidAsk = q.bid_ask as
    | { bids?: { price: number; volume: number }[]; asks?: { price: number; volume: number }[] }
    | undefined;

  const clsIndustry =
    ov?.classification?.industry ||
    (typeof q.industry === "string" ? q.industry : null) ||
    null;
  const clsBoards = ov?.classification?.boards || [];
  const clsTags = ov?.classification?.tags || [];

  const assignTagHere = async (tag: string) => {
    const name = tag.trim();
    if (!name || !symbol) return;
    setTagBusy(true);
    try {
      const res = await fetch("/api/tags/assign", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbols: [symbol],
          tag: name,
          reason: "个股全景页手动打标",
          created_by: "user",
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(
          (typeof data.detail === "string" && data.detail) ||
            (typeof data.error === "string" && data.error) ||
            `HTTP ${res.status}`,
        );
      }
      setTagPickerOpen(false);
      await loadTagOpts();
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setTagBusy(false);
    }
  };

  const removeTagHere = async (tagName: string) => {
    if (!window.confirm(`移除标签「${tagName}」？`)) return;
    setTagBusy(true);
    try {
      const res = await fetch("/api/tags/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbols: [symbol], tag: tagName }),
      });
      if (!res.ok) throw new Error(await res.text());
      await loadTagOpts();
      await load();
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setTagBusy(false);
    }
  };

  const num = (k: string) => {
    const v = q[k];
    return typeof v === "number" ? v : v == null ? null : Number(v);
  };
  const cell = (k: string, digits = 2, suffix = "") => {
    const v = num(k);
    if (v == null || Number.isNaN(v)) return "—";
    return `${fmt(v, digits)}${suffix}`;
  };

  const liveBars = ((ov?.kline?.data as { bars?: Array<Record<string, number | string>> })?.bars ||
    []) as Array<{
    date: string;
    open: number;
    close: number;
    low: number;
    high: number;
    volume: number;
    avg?: number | null;
    time?: string | null;
  }>;
  const kdata = ov?.kline?.data as
    | {
        ma5?: (number | null)[];
        ma10?: (number | null)[];
        ma20?: (number | null)[];
        prev_close?: number | null;
      }
    | undefined;
  const series = ov?.indicators?.series || ov?.kline?.indicators;
  const isLiveMinuteTab = klinePeriod === "minute" || klinePeriod === "minute5d";
  const isHistMinuteDay = klinePeriod === "minute" && minuteDate !== todayYmd();
  const isStoredCandle = klinePeriod === "m30" || klinePeriod === "m60";
  const isMinute = isLiveMinuteTab;
  const useHist = isHistMinuteDay || isStoredCandle;
  const bars = useHist ? histBars : liveBars;
  const dataPeriod = String(
    (ov?.kline?.data as { period?: string } | undefined)?.period ||
      (ov?.kline as { period?: string } | undefined)?.period ||
      "",
  ).toLowerCase();
  const minuteDataReady =
    isMinute &&
    !isHistMinuteDay &&
    dataPeriod === klinePeriod &&
    ((ov?.kline?.source || "").includes("minute") || liveBars.some((b) => String(b.date).includes(":")));
  const minutePrevClose =
    (typeof kdata?.prev_close === "number" ? kdata.prev_close : null) ??
    (typeof q.prev_close === "number" ? (q.prev_close as number) : null);

  const histMa5 = useMemo(
    () => (isStoredCandle ? rollingMa(histBars.map((b) => b.close), 5) : []),
    [isStoredCandle, histBars],
  );
  const histMa10 = useMemo(
    () => (isStoredCandle ? rollingMa(histBars.map((b) => b.close), 10) : []),
    [isStoredCandle, histBars],
  );
  const histMa20 = useMemo(
    () => (isStoredCandle ? rollingMa(histBars.map((b) => b.close), 20) : []),
    [isStoredCandle, histBars],
  );

  const candleOption = useMemo(() => {
    if (isMinute && !isStoredCandle) return null;
    if (isStoredCandle && histBars.length === 0) return null;
    const src = isStoredCandle ? histBars : liveBars;
    const dates = src.map((b) => b.date);
    const ohlc = src.map((b) => [b.open, b.close, b.low, b.high]);
    const vols = src.map((b) => b.volume);
    const ma5 = isStoredCandle ? histMa5 : kdata?.ma5 || [];
    const ma10 = isStoredCandle ? histMa10 : kdata?.ma10 || [];
    const ma20 = isStoredCandle ? histMa20 : kdata?.ma20 || [];
    return {
      backgroundColor: "transparent",
      animation: false,
      legend: {
        data: ["K线", "MA5", "MA10", "MA20", "成交量"],
        textStyle: { color: tokens.text.muted, fontSize: 11 },
        top: 0,
      },
      tooltip: { trigger: "axis", axisPointer: { type: "cross" } },
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      grid: [
        { left: 48, right: 16, top: 36, height: "52%" },
        { left: 48, right: 16, top: "72%", height: "18%" },
      ],
      xAxis: [
        {
          type: "category",
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: tokens.border.line } },
          axisLabel: { show: false },
          min: "dataMin",
          max: "dataMax",
        },
        {
          type: "category",
          gridIndex: 1,
          data: dates,
          boundaryGap: true,
          axisLine: { lineStyle: { color: tokens.border.line } },
          axisLabel: { color: tokens.text.muted, fontSize: 10 },
          min: "dataMin",
          max: "dataMax",
        },
      ],
      yAxis: [
        {
          scale: true,
          splitLine: { lineStyle: { color: tokens.border.line } },
          axisLabel: { color: tokens.text.muted, fontSize: 10 },
        },
        {
          scale: true,
          gridIndex: 1,
          splitNumber: 2,
          axisLabel: { show: false },
          splitLine: { show: false },
        },
      ],
      dataZoom: [
        { type: "inside", xAxisIndex: [0, 1], start: isStoredCandle ? 0 : 60, end: 100 },
        {
          type: "slider",
          xAxisIndex: [0, 1],
          bottom: 4,
          height: 18,
          borderColor: tokens.border.line,
          textStyle: { color: tokens.text.muted },
        },
      ],
      series: [
        {
          name: "K线",
          type: "candlestick",
          data: ohlc,
          itemStyle: {
            color: tokens.up,
            color0: tokens.down,
            borderColor: tokens.up,
            borderColor0: tokens.down,
          },
        },
        {
          name: "MA5",
          type: "line",
          data: ma5,
          showSymbol: false,
          lineStyle: { width: 1, color: tokens.accent },
        },
        {
          name: "MA10",
          type: "line",
          data: ma10,
          showSymbol: false,
          lineStyle: { width: 1, color: tokens.info },
        },
        {
          name: "MA20",
          type: "line",
          data: ma20,
          showSymbol: false,
          lineStyle: { width: 1, color: tokens.warn },
        },
        {
          name: "成交量",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 1,
          data: vols,
          itemStyle: {
            color: (p: { dataIndex: number }) => {
              const b = src[p.dataIndex];
              if (!b) return tokens.border.line;
              return b.close >= b.open ? tokens.up : tokens.down;
            },
          },
        },
      ],
    };
  }, [
    isMinute,
    isStoredCandle,
    histBars,
    liveBars,
    histMa5,
    histMa10,
    histMa20,
    kdata,
    tokens,
    themeId,
  ]);

  const macdOption = useMemo(() => {
    const m = series?.macd;
    const dates = series?.dates || bars.map((b) => b.date);
    if (!m) return null;
    return {
      backgroundColor: "transparent",
      legend: { data: ["DIF", "DEA", "HIST"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        splitLine: { lineStyle: { color: tokens.border.line } },
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      dataZoom: [{ type: "inside", start: 60, end: 100 }],
      series: [
        { name: "DIF", type: "line", data: m.dif, showSymbol: false, lineStyle: { width: 1, color: tokens.accent } },
        { name: "DEA", type: "line", data: m.dea, showSymbol: false, lineStyle: { width: 1, color: tokens.info } },
        {
          name: "HIST",
          type: "bar",
          data: m.hist,
          itemStyle: {
            color: (p: { value: number }) =>
              p.value >= 0 ? accentAlpha({ ...tokens, accent: tokens.up }, 0.7) : accentAlpha({ ...tokens, accent: tokens.down }, 0.7),
          },
        },
      ],
    };
  }, [series, bars, tokens, themeId]);

  const kdjOption = useMemo(() => {
    const k = series?.kdj;
    const dates = series?.dates || bars.map((b) => b.date);
    if (!k) return null;
    return {
      backgroundColor: "transparent",
      legend: { data: ["K", "D", "J"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        min: 0,
        max: 100,
        splitLine: { lineStyle: { color: tokens.border.line } },
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      dataZoom: [{ type: "inside", start: 60, end: 100 }],
      series: [
        { name: "K", type: "line", data: k.k, showSymbol: false, lineStyle: { width: 1, color: tokens.accent } },
        { name: "D", type: "line", data: k.d, showSymbol: false, lineStyle: { width: 1, color: tokens.info } },
        { name: "J", type: "line", data: k.j, showSymbol: false, lineStyle: { width: 1, color: tokens.warn } },
      ],
    };
  }, [series, bars, tokens, themeId]);

  const bollOption = useMemo(() => {
    const b = series?.bollinger;
    const dates = series?.dates || bars.map((x) => x.date);
    if (!b) return null;
    return {
      backgroundColor: "transparent",
      legend: { data: ["收盘", "中轨", "上轨", "下轨"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        scale: true,
        splitLine: { lineStyle: { color: tokens.border.line } },
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      dataZoom: [{ type: "inside", start: 60, end: 100 }],
      series: [
        {
          name: "收盘",
          type: "line",
          data: bars.map((x) => x.close),
          showSymbol: false,
          lineStyle: { width: 1.2, color: tokens.text.primary },
        },
        { name: "中轨", type: "line", data: b.mid, showSymbol: false, lineStyle: { width: 1, color: tokens.accent } },
        { name: "上轨", type: "line", data: b.upper, showSymbol: false, lineStyle: { width: 1, color: tokens.up } },
        { name: "下轨", type: "line", data: b.lower, showSymbol: false, lineStyle: { width: 1, color: tokens.down } },
      ],
    };
  }, [series, bars, tokens, themeId]);

  const seriesAny = series as Record<string, any> | undefined;

  const rsiOption = useMemo(() => {
    const r = seriesAny?.rsi;
    const dates = seriesAny?.dates || bars.map((b) => b.date);
    if (!r) return null;
    return {
      backgroundColor: "transparent",
      legend: { data: ["RSI6", "RSI12", "RSI24"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        min: 0,
        max: 100,
        splitLine: { lineStyle: { color: tokens.border.line } },
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      dataZoom: [{ type: "inside", start: 60, end: 100 }],
      series: [
        { name: "RSI6", type: "line", data: r.rsi6, showSymbol: false, lineStyle: { width: 1, color: tokens.accent } },
        { name: "RSI12", type: "line", data: r.rsi12, showSymbol: false, lineStyle: { width: 1, color: tokens.info } },
        { name: "RSI24", type: "line", data: r.rsi24, showSymbol: false, lineStyle: { width: 1, color: tokens.warn } },
      ],
    };
  }, [seriesAny, bars, tokens, themeId]);

  const cciOption = useMemo(() => {
    const c = seriesAny?.cci;
    const dates = seriesAny?.dates || bars.map((b) => b.date);
    if (!c) return null;
    return {
      backgroundColor: "transparent",
      legend: { data: ["CCI"], textStyle: { color: tokens.text.muted, fontSize: 11 } },
      tooltip: { trigger: "axis" },
      grid: { left: 48, right: 16, top: 28, bottom: 24 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        splitLine: { lineStyle: { color: tokens.border.line } },
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      dataZoom: [{ type: "inside", start: 60, end: 100 }],
      series: [
        { name: "CCI", type: "line", data: c.values, showSymbol: false, lineStyle: { width: 1.2, color: tokens.accent } },
      ],
    };
  }, [seriesAny, bars, tokens, themeId]);

  const toggleWatch = async () => {
    const sym = bareCode || symbol;
    if (!sym || watchBusy) return;
    setWatchBusy(true);
    try {
      if (inWatchlist) {
        const ok = window.confirm(`确定将 ${sym} 移出自选？`);
        if (!ok) return;
        const res = await fetch(`/api/memory/watchlist/${encodeURIComponent(sym)}`, {
          method: "DELETE",
        });
        if (!res.ok && res.status !== 404) throw new Error(await res.text());
        setInWatchlist(false);
      } else {
        const res = await fetch("/api/memory/watchlist", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ symbol: sym, name: name || undefined }),
        });
        if (!res.ok) throw new Error(await res.text());
        setInWatchlist(true);
      }
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setWatchBusy(false);
    }
  };

  const startAnalysis = () => {
    const msg = `分析一下 #${ov?.symbol || symbol} ${name}，给出研究要点。`;
    navigate(`/chat?q=${encodeURIComponent(msg)}`);
  };

  const fin = (ov?.financials?.data || {}) as Record<string, unknown>;
  const cards = (ov?.cards?.items || []) as Array<Record<string, unknown>>;
  const cases = (ov?.cases?.items || []) as Array<Record<string, unknown>>;
  const nodes = (ov?.graph?.nodes || []) as Array<Record<string, unknown>>;
  const newsItems = (ov?.news?.items || []) as Array<Record<string, unknown>>;
  const annItems = (ov?.announcements?.items || []) as Array<Record<string, unknown>>;
  const disclosureItems = (ov?.disclosure_schedule?.items || []) as Array<
    Record<string, unknown>
  >;

  return (
    <div className="w-full space-y-4">
      {/* Header */}
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <p className="text-[12px] text-muted">
            <Link className="text-accent" to="/stocks">
              行情中心
            </Link>{" "}
            / 个股全景
          </p>
          <div className="mt-1 flex flex-wrap items-baseline gap-3">
            <h1 className="font-num text-page font-semibold text-ink">
              {ov?.symbol || symbol}
              {name ? (
                <span className="ml-2 font-sans text-[18px] font-normal text-muted">{name}</span>
              ) : null}
            </h1>
            {board ? <Badge tone="info">{board}</Badge> : null}
            <Prov
              source={qSrc}
              asof={qAsOf}
              className="font-num text-[28px] font-semibold"
              tone={up ? "text-up" : "text-down"}
              value={fmt(last)}
            />
            <Prov
              source={qSrc}
              asof={qAsOf}
              className="font-num text-[16px]"
              tone={up ? "text-up" : "text-down"}
              value={chg == null ? "—" : `${chg >= 0 ? "+" : ""}${fmt(chg)}%`}
            />
            <Badge tone="muted">{formatDataAsOf(qAsOf)}</Badge>
            <SourceBadge source={qSrc} />
            {demo ? <Badge tone="warn">演示</Badge> : null}
          </div>
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" onClick={() => void load()} disabled={loading}>
            {loading ? "加载中…" : "刷新"}
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void toggleWatch()}
            disabled={watchBusy || !bareCode}
          >
            {watchBusy ? "…" : inWatchlist ? "移出自选" : "加自选"}
          </Button>
          <Button size="sm" onClick={startAnalysis}>
            发起分析
          </Button>
        </div>
      </div>

      {/* 行业 / 板块 / 标签 */}
      <div className="rounded-[8px] border border-line bg-panel px-4 py-3">
        <div className="flex flex-wrap items-start gap-x-6 gap-y-2 text-[12px]">
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-muted">所属行业</span>
            {clsIndustry ? (
              <Badge tone="info">{clsIndustry}</Badge>
            ) : (
              <span className="text-muted">—</span>
            )}
          </div>
          <div className="flex max-w-full flex-wrap items-center gap-1.5">
            <span className="shrink-0 text-muted">所属板块</span>
            {clsBoards.length === 0 ? (
              <span className="text-muted">—</span>
            ) : (
              clsBoards.map((b) => (
                <Badge key={b.id || b.name} tone="muted" title={b.type}>
                  {b.name}
                </Badge>
              ))
            )}
          </div>
          <div className="flex max-w-full flex-wrap items-center gap-1.5">
            <span className="shrink-0 text-muted">标签</span>
            {clsTags.map((t) => (
              <button
                key={t.id || t.name}
                type="button"
                title={t.reason ? `reason: ${t.reason}（点击移除）` : "点击移除"}
                onClick={() => void removeTagHere(t.name)}
                className="inline-flex items-center gap-0.5 rounded-[4px] border px-1.5 py-0.5 text-[11px] hover:border-up/50"
                style={
                  t.color
                    ? {
                        backgroundColor: `${t.color}33`,
                        borderColor: t.color,
                      }
                    : undefined
                }
              >
                {t.name}
                <span className="text-muted">×</span>
              </button>
            ))}
            <button
              type="button"
              className="rounded border border-dashed border-line px-1.5 py-0.5 text-[11px] text-accent hover:border-accent-dim"
              disabled={tagBusy}
              onClick={() => setTagPickerOpen(true)}
            >
              + 加标签
            </button>
            <Link to="/tags" className="text-[11px] text-muted hover:text-accent">
              管理
            </Link>
          </div>
        </div>
      </div>

      {/* Baidu-style metric grid + order book */}
      <div className="grid gap-3 lg:grid-cols-[1fr_220px]">
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:grid-cols-3 md:grid-cols-5">
            {(
              [
                ["今开", cell("open"), "open"],
                ["昨收", cell("prev_close"), "prev_close"],
                ["最高", cell("high"), "high", up ? "text-up" : undefined],
                ["最低", cell("low"), "low", up ? undefined : "text-down"],
                ["均价", cell("avg_price"), "avg_price"],
                ["振幅", cell("amplitude", 2, "%"), "amplitude"],
                ["换手率", cell("turnover_rate", 2, "%"), "turnover_rate"],
                ["量比", cell("volume_ratio"), "volume_ratio"],
                ["成交量", fmtVol(num("volume")), "volume"],
                ["成交额", fmtVol(num("amount")), "amount"],
                ["内盘", fmtVol(num("inner_vol")), "inner_vol"],
                ["外盘", fmtVol(num("outer_vol")), "outer_vol"],
                ["市盈率(TTM)", cell("pe_ttm"), "pe_ttm"],
                ["市盈率(静)", cell("pe_static"), "pe_static"],
                ["市净率", cell("pb"), "pb"],
                ["市销率", cell("ps_ttm"), "ps_ttm"],
                ["总市值", fmtYi(num("total_market_cap")), "total_market_cap"],
                ["流通市值", fmtYi(num("circ_market_cap")), "circ_market_cap"],
                ["52周最高", cell("high_52w"), "high_52w"],
                ["52周最低", cell("low_52w"), "low_52w"],
                ["涨停价", cell("limit_up"), "limit_up", "text-up"],
                ["跌停价", cell("limit_down"), "limit_down", "text-down"],
                ["委比", cell("weibi", 2, "%"), "weibi"],
                ["涨跌额", cell("last") === "—" || cell("prev_close") === "—" ? "—" : fmt((last || 0) - (num("prev_close") || 0)), "last", up ? "text-up" : "text-down"],
                ["所属行业", String(q.industry || "—"), "industry"],
              ] as [string, string, string, string?][]
            ).map(([label, value, key, tone]) => (
              <MetricCell
                key={key + label}
                label={label}
                value={value}
                field={fields[key]}
                fallbackSource={qSrc}
                fallbackAsof={qAsOf}
                tone={tone}
              />
            ))}
          </div>
        </div>
        <OrderBook
          bidAsk={bidAsk}
          last={last}
          weibi={num("weibi")}
          source={qSrc}
          asof={qAsOf}
        />
      </div>

      {demo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      {bareCode ? <CapitalFlowMiniCard symbol={bareCode} /> : null}

      <BusinessSegmentsCard payload={ov?.business_segments ?? null} />

      <SupplyChainCard
        items={(ov?.supply_chain?.items || []) as never}
        error={
          ov?.supply_chain?.ok === false
            ? String(ov.supply_chain.error || "供应链加载失败")
            : null
        }
      />

      <div className="grid gap-4 xl:grid-cols-[1fr_320px]">
        <div className="space-y-4">
          {/* K-line / minute */}
          <Card className="hover:border-line">
            <CardHeader
              title={
                isMinute || isHistMinuteDay
                  ? `${PERIODS.find((p) => p.id === klinePeriod)?.label || "分时"}`
                  : `${PERIODS.find((p) => p.id === klinePeriod)?.label || "K线"} · MA5/10/20`
              }
              subtitle={
                useHist
                  ? histMeta?.sources?.length
                    ? `落库 · ${(histMeta.sources || []).join("/")}`
                    : "stock_minute_bars"
                  : ov?.kline?.source || "query_kline"
              }
              action={
                <div className="flex flex-wrap items-center gap-1.5">
                  <div className="flex overflow-hidden rounded-[6px] border border-line text-[11px]">
                    {PERIODS.map((p) => (
                      <button
                        key={p.id}
                        type="button"
                        className={[
                          "border-l border-line px-2 py-0.5 first:border-l-0",
                          klinePeriod === p.id ? "bg-elevated text-accent" : "text-muted",
                        ].join(" ")}
                        onClick={() => {
                          setKlinePeriod(p.id);
                          if (p.id === "minute" || p.id === "minute5d") {
                            setKlineSource("live");
                          }
                        }}
                      >
                        {p.label}
                      </button>
                    ))}
                  </div>
                  {klinePeriod === "minute" ? (
                    <label className="flex items-center gap-1 text-[11px] text-muted">
                      日期
                      <input
                        type="date"
                        className="rounded border border-line bg-base px-1.5 py-0.5 font-num text-[12px] text-ink"
                        value={minuteDate}
                        max={todayYmd()}
                        onChange={(e) => setMinuteDate(e.target.value || todayYmd())}
                      />
                    </label>
                  ) : null}
                  {isStoredCandle ? (
                    <>
                      <label className="flex items-center gap-1 text-[11px] text-muted">
                        起
                        <input
                          type="date"
                          className="rounded border border-line bg-base px-1.5 py-0.5 font-num text-[12px] text-ink"
                          value={mRangeStart}
                          onChange={(e) => setMRangeStart(e.target.value || daysAgoYmd(7))}
                        />
                      </label>
                      <label className="flex items-center gap-1 text-[11px] text-muted">
                        止
                        <input
                          type="date"
                          className="rounded border border-line bg-base px-1.5 py-0.5 font-num text-[12px] text-ink"
                          value={mRangeEnd}
                          max={todayYmd()}
                          onChange={(e) => setMRangeEnd(e.target.value || todayYmd())}
                        />
                      </label>
                    </>
                  ) : null}
                  {!isMinute && !isStoredCandle && !isHistMinuteDay ? (
                    <div className="flex overflow-hidden rounded-[6px] border border-line text-[11px]">
                      <button
                        type="button"
                        className={[
                          "px-2 py-0.5",
                          klineSource === "live" ? "bg-elevated text-accent" : "text-muted",
                        ].join(" ")}
                        onClick={() => setKlineSource("live")}
                      >
                        实时源
                      </button>
                      <button
                        type="button"
                        className={[
                          "border-l border-line px-2 py-0.5",
                          klineSource === "qlib" ? "bg-elevated text-accent" : "text-muted",
                        ].join(" ")}
                        title="使用本地 Qlib 二进制（断网可用）"
                        onClick={() => setKlineSource("qlib")}
                      >
                        qlib 本地
                      </button>
                    </div>
                  ) : null}
                  {useHist ? (
                    <Badge tone={histMeta && histMeta.count > 0 ? "fresh" : "muted"}>
                      {histMeta && histMeta.count > 0
                        ? `落库 · ${(histMeta.sources || [])
                            .map((s) =>
                              s.includes("tx") || s.includes("tencent")
                                ? "腾讯"
                                : s.includes("ths")
                                  ? "同花顺"
                                  : s.includes("em")
                                    ? "东财"
                                    : s,
                            )
                            .join("/") || "DB"}`
                        : "落库"}
                    </Badge>
                  ) : isMinute ? (
                    <Badge tone="info">实时</Badge>
                  ) : (
                    <SourceBadge source={ov?.kline?.source} />
                  )}
                  {!useHist ? (
                    <Badge tone="muted">{formatDataAsOf(ov?.kline?.data_asof)}</Badge>
                  ) : null}
                </div>
              }
            />
            {coverage?.periods ? (
              <p className="border-b border-line px-4 py-1.5 text-[11px] text-muted">
                分钟线落库覆盖：5分钟
                {coverage.periods["5"]?.min_date
                  ? ` 自 ${String(coverage.periods["5"].min_date).slice(5)} 起`
                  : " 暂无"}
                {" · "}
                30分钟
                {coverage.periods["30"]?.min_date && coverage.periods["30"]?.max_date
                  ? ` ${String(coverage.periods["30"].min_date).slice(5)} ~ ${String(coverage.periods["30"].max_date).slice(5)}`
                  : " 暂无"}
                {coverage.periods["60"]?.count
                  ? ` · 60分钟 ${String(coverage.periods["60"].min_date || "").slice(5)} ~ ${String(coverage.periods["60"].max_date || "").slice(5)}`
                  : ""}
              </p>
            ) : null}
            {useHist && histLoading ? (
              <EmptyBlock hint="落库分钟线加载中…" />
            ) : useHist && (!histMeta || histMeta.count === 0) ? (
              <EmptyBlock
                hint={
                  klinePeriod === "m30" || klinePeriod === "m60"
                    ? `该时段分钟线未落库（落库自 2026-07-27 起积累，30 分钟历史已回填至 ${
                        coverage?.periods?.["30"]?.max_date ||
                        coverage?.periods?.["30"]?.min_date ||
                        "—"
                      }）`
                    : `该时段分钟线未落库（落库自 2026-07-27 起积累，30 分钟历史已回填至 ${
                        coverage?.periods?.["30"]?.max_date || "—"
                      }）`
                }
              />
            ) : isMinute && !isHistMinuteDay && !minuteDataReady ? (
              <EmptyBlock
                hint={
                  loading
                    ? klinePeriod === "minute5d"
                      ? "五日分时加载中…"
                      : "分时加载中…"
                    : ov?.kline?.error
                      ? String(ov.kline.error)
                      : klinePeriod === "minute5d"
                        ? "五日分时暂无数据"
                        : "分时暂无数据"
                }
              />
            ) : bars.length === 0 ? (
              <EmptyBlock
                hint={
                  ov?.kline?.error
                    ? String(ov.kline.error)
                    : ov?.kline?.summary
                      ? String(ov.kline.summary)
                      : "K 线暂无数据"
                }
              />
            ) : isMinute || isHistMinuteDay ? (
              <div className="px-2 pb-2">
                <MinuteChart
                  bars={bars}
                  prevClose={minutePrevClose}
                  mode={klinePeriod === "minute5d" ? "minute5d" : "minute"}
                  height={360}
                  dataAsOf={useHist ? histBars[histBars.length - 1]?.date : ov?.kline?.data_asof}
                />
              </div>
            ) : (
              <div className="px-2 pb-2">
                <ReactECharts option={candleOption} style={{ height: 360 }} opts={{ renderer: "canvas" }} />
              </div>
            )}
          </Card>

          {/* Indicators — daily+ only */}
          {!isMinute && !isStoredCandle && !isHistMinuteDay ? (
          <>
          <div className="grid gap-4 lg:grid-cols-3">
            <IndCard
              title="MACD"
              source={ov?.indicators?.macd_point?.source || series?.source}
              asof={ov?.indicators?.macd_point?.data_asof || series?.data_asof}
              latest={series?.macd?.latest}
              labels={["DIF", "DEA", "HIST"]}
              keys={["dif", "dea", "hist"]}
              option={macdOption}
              empty={!macdOption}
            />
            <IndCard
              title="KDJ"
              source={ov?.indicators?.kdj_point?.source || series?.source}
              asof={ov?.indicators?.kdj_point?.data_asof || series?.data_asof}
              latest={series?.kdj?.latest as Record<string, number | null> | undefined}
              labels={["K", "D", "J"]}
              keys={["k", "d", "j"]}
              option={kdjOption}
              empty={!kdjOption}
            />
            <IndCard
              title="布林带"
              source={ov?.indicators?.bollinger_point?.source || series?.source}
              asof={ov?.indicators?.bollinger_point?.data_asof || series?.data_asof}
              latest={series?.bollinger?.latest as Record<string, number | null> | undefined}
              labels={["中轨", "上轨", "下轨"]}
              keys={["mid", "upper", "lower"]}
              option={bollOption}
              empty={!bollOption}
            />
          </div>
          <div className="grid gap-4 lg:grid-cols-2">
            <IndCard
              title="RSI(6/12/24)"
              source={seriesAny?.source}
              asof={seriesAny?.data_asof}
              latest={seriesAny?.rsi?.latest}
              labels={["RSI6", "RSI12", "RSI24"]}
              keys={["rsi6", "rsi12", "rsi24"]}
              option={rsiOption}
              empty={!rsiOption}
            />
            <IndCard
              title="CCI(14)"
              source={seriesAny?.source}
              asof={seriesAny?.data_asof}
              latest={seriesAny?.cci?.latest}
              labels={["CCI"]}
              keys={["cci"]}
              option={cciOption}
              empty={!cciOption}
            />
          </div>
          </>
          ) : null}

          {/* Fundamentals */}
          <Card className="hover:border-line">
            <CardHeader
              title="基本面"
              subtitle={ov?.financials?.source || "query_financials"}
              action={
                <div className="flex items-center gap-1.5">
                  <SourceBadge source={ov?.financials?.source} />
                  <Badge tone="muted">{formatDataAsOf(ov?.financials?.data_asof)}</Badge>
                </div>
              }
            />
            {!ov?.financials?.ok && !fin.pe && !fin.roe ? (
              <EmptyBlock
                hint={
                  ov?.financials?.error
                    ? String(ov.financials.error)
                    : ov?.financials?.summary
                      ? String(ov.financials.summary)
                      : "基本面暂无数据"
                }
              />
            ) : (
              <div className="grid grid-cols-2 gap-3 px-4 py-3 sm:grid-cols-3 lg:grid-cols-6">
                {(
                  [
                    ["市盈率(PE)", fin.pe, "最新价 ÷ 每股收益(TTM)"],
                    ["市净率(PB)", fin.pb, "最新价 ÷ 每股净资产"],
                    ["净资产收益率(ROE)%", fin.roe, "净利润 ÷ 净资产"],
                    ["营收同比%", fin.revenue_yoy, "营业收入同比增长率"],
                    ["净利同比%", fin.net_profit_yoy, "归母净利润同比增长率"],
                    ["报告期", fin.report_date, "最近财报报告期"],
                    [
                      "业绩预告",
                      fin.forecast ?? fin.earnings_forecast ?? null,
                      "当前未接入业绩预告数据源，故显示为缺省",
                    ],
                  ] as [string, unknown, string][]
                ).map(([label, val, hint]) => (
                  <div key={label} title={val == null || val === "" ? hint : hint}>
                    <p className="text-[11px] text-muted">{label}</p>
                    <Prov
                      source={ov?.financials?.source}
                      asof={ov?.financials?.data_asof}
                      className="font-num text-[14px] text-ink"
                      value={typeof val === "number" ? fmt(val) : val ? String(val) : "—"}
                    />
                  </div>
                ))}
              </div>
            )}
          </Card>
        </div>

        {/* Right rail */}
        <aside className="space-y-4">
          <Card className="hover:border-line">
            <CardHeader title="分析卡片" subtitle={`${cards.length} 条`} />
            {cards.length === 0 ? (
              <EmptyBlock hint="暂无该标的分析卡片" />
            ) : (
              <ul className="max-h-56 divide-y divide-line overflow-auto">
                {cards.map((c) => (
                  <li key={String(c.id)} className="px-4 py-2.5">
                    <p className="text-[13px] text-ink">{String(c.title || "")}</p>
                    <div className="mt-1 flex flex-wrap gap-1.5 text-[11px]">
                      <Badge tone="accent">{String(c.view || "关注")}</Badge>
                      <Badge tone="muted">
                        置信 {(Number(c.confidence || 0) * 100).toFixed(0)}%
                      </Badge>
                      {c.hit === true ? (
                        <Badge tone="fresh">回检命中</Badge>
                      ) : c.hit === false ? (
                        <Badge tone="stale">回检未中</Badge>
                      ) : null}
                    </div>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card className="hover:border-line">
            <CardHeader title="选股案例" subtitle={`${cases.length} 条`} />
            {cases.length === 0 ? (
              <EmptyBlock hint="暂无关联选股案例" />
            ) : (
              <ul className="max-h-48 divide-y divide-line overflow-auto">
                {cases.map((c) => (
                  <li key={String(c.id)} className="px-4 py-2.5">
                    <Link className="text-[13px] text-accent" to="/research">
                      {String(c.stance || "关注")} · {String(c.symbol)}
                    </Link>
                    <p className="mt-1 line-clamp-2 text-[11px] text-muted">
                      {String(c.thesis || "")}
                    </p>
                    <p className="mt-1 text-[10px] text-muted">
                      {formatDataAsOf(c.data_asof as string)}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Card>

          <Card className="hover:border-line">
            <CardHeader title="图谱关联" subtitle="仅行业 / 供应链边（BELONGS_TO·SUPPLIES·SUPPLIES_TO）" />
            {nodes.length === 0 ? (
              <EmptyBlock hint={ov?.graph?.unavailable_hint || "图谱暂无关联实体"} />
            ) : (
              <ul className="flex flex-wrap gap-1.5 px-4 py-3">
                {nodes
                  .filter((n) => String(n.name || "") !== `公司_${ov?.symbol || symbol}`)
                  .slice(0, 24)
                  .map((n) => {
                    const edge = (ov?.graph?.edges || []).find((e) => {
                      const er = e as Record<string, unknown>;
                      return (
                        String(er.source) === String(n.id) || String(er.target) === String(n.id)
                      );
                    }) as Record<string, unknown> | undefined;
                    const rel = edge?.type ? String(edge.type) : String(n.label || "");
                    return (
                      <Badge
                        key={String(n.id || n.name)}
                        tone="muted"
                        title={rel}
                      >
                        {rel === "BELONGS_TO" || String(n.label) === "Industry"
                          ? `行业·${String(n.name || n.id)}`
                          : String(n.name || n.id)}
                      </Badge>
                    );
                  })}
              </ul>
            )}
          </Card>

          <Card className="hover:border-line">
            <CardHeader
              title="最新公告"
              subtitle={ov?.announcements?.source || "cninfo"}
              action={
                <div className="flex items-center gap-1.5">
                  <SourceBadge source={ov?.announcements?.source} />
                  <Badge tone="muted">{formatDataAsOf(ov?.announcements?.data_asof)}</Badge>
                </div>
              }
            />
            {disclosureItems.length > 0 ? (
              <div className="border-b border-line px-4 py-2">
                <p className="text-[11px] text-muted">披露预约</p>
                <ul className="mt-1 space-y-1">
                  {disclosureItems.slice(0, 3).map((d, i) => (
                    <li key={i} className="text-[12px] text-ink">
                      {String(d.title || d.expected_hint || "预约披露")}
                      {d.first_appointment || d.published_at ? (
                        <span className="ml-1 text-[10px] text-muted">
                          {formatCnDate(String(d.first_appointment || d.published_at || ""))}
                        </span>
                      ) : null}
                    </li>
                  ))}
                </ul>
              </div>
            ) : ov?.disclosure_schedule?.unavailable_hint ? (
              <p
                className="border-b border-line px-4 py-2 text-[11px] text-muted"
                title={String(ov.disclosure_schedule.unavailable_hint)}
              >
                披露预约：—
              </p>
            ) : null}
            {annItems.length === 0 ? (
              <EmptyBlock
                hint={
                  ov?.announcements?.unavailable_hint
                    ? String(ov.announcements.unavailable_hint)
                    : ov?.announcements?.error
                      ? String(ov.announcements.error)
                      : ov?.announcements?.summary
                        ? String(ov.announcements.summary)
                        : "暂无公告"
                }
              />
            ) : (
              <ul className="max-h-72 divide-y divide-line overflow-auto">
                {annItems.slice(0, 12).map((a, i) => {
                  const pdf = a.pdf_url ? String(a.pdf_url) : "";
                  const href = pdf || (a.url ? String(a.url) : "#");
                  const cat = String(a.category || "其他");
                  return (
                    <li key={String(a.id || i)} className="px-4 py-2.5">
                      <div className="flex items-start gap-2">
                        <Badge tone="muted">{cat}</Badge>
                        <a
                          className="flex-1 text-[13px] text-ink hover:text-accent"
                          href={href}
                          target="_blank"
                          rel="noreferrer"
                          title={[
                            ov?.announcements?.source,
                            formatDataAsOf(String(a.published_at || ov?.announcements?.data_asof || "")),
                            pdf ? "点击打开 PDF" : "详情页",
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        >
                          {String(a.title || "无标题")}
                        </a>
                      </div>
                      <p className="mt-1 text-[10px] text-muted">
                        {formatCnDate(String(a.published_at || ""))}
                        {pdf ? " · PDF" : ""}
                      </p>
                    </li>
                  );
                })}
              </ul>
            )}
          </Card>

          <Card className="hover:border-line">
            <CardHeader
              title="最新新闻"
              subtitle={ov?.news?.source}
              action={
                <div className="flex items-center gap-1.5">
                  <SourceBadge source={ov?.news?.source} />
                  <Badge tone="muted">{formatDataAsOf(ov?.news?.data_asof)}</Badge>
                </div>
              }
            />
            {newsItems.length === 0 ? (
              <EmptyBlock
                hint={
                  ov?.news?.summary && String(ov.news.summary).includes("暂不可用")
                    ? String(ov.news.summary)
                    : ov?.news?.error
                      ? String(ov.news.error)
                      : ov?.news?.ok === false
                        ? "新闻源（东财）暂不可用"
                        : "暂无新闻"
                }
              />
            ) : (
              <ul className="max-h-64 divide-y divide-line overflow-auto">
                {newsItems.map((n, i) => (
                  <li key={i} className="px-4 py-2.5">
                    <a
                      className="text-[13px] text-ink hover:text-accent"
                      href={String(n.url || "#")}
                      target="_blank"
                      rel="noreferrer"
                      title={[ov?.news?.source, formatDataAsOf(String(n.published_at || ov?.news?.data_asof || ""))].join(" · ")}
                    >
                      {String(n.title || "无标题")}
                    </a>
                    <p className="mt-1 text-[10px] text-muted">
                      {formatCnDateTime(String(n.published_at || ""))}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </aside>
      </div>

      <TagAssignPicker
        open={tagPickerOpen}
        tags={tagOpts}
        mode="assign"
        busy={tagBusy}
        title="添加标签"
        subtitle={symbol ? `标的 ${symbol}` : undefined}
        onClose={() => {
          if (!tagBusy) setTagPickerOpen(false);
        }}
        onAssign={(tagName) => void assignTagHere(tagName)}
      />
    </div>
  );
}

function IndCard({
  title,
  source,
  asof,
  latest,
  labels,
  keys,
  option,
  empty,
}: {
  title: string;
  source?: string;
  asof?: string | null;
  latest?: Record<string, number | null | undefined>;
  labels: string[];
  keys: string[];
  option: object | null;
  empty: boolean;
}) {
  return (
    <Card className="hover:border-line">
      <CardHeader
        title={title}
        subtitle={source}
        action={
          <div className="flex items-center gap-1.5">
            <SourceBadge source={source} />
            <Badge tone="muted">{formatDataAsOf(asof)}</Badge>
          </div>
        }
      />
      {empty || !option ? (
        <EmptyBlock hint="指标依赖 K 线，暂无序列" />
      ) : (
        <>
          <div className="flex flex-wrap gap-3 px-4 pb-1 text-[12px]">
            {labels.map((lb, i) => (
              <Prov
                key={lb}
                source={source}
                asof={asof}
                className="font-num text-muted"
                value={
                  <>
                    {lb}{" "}
                    <span className="text-ink">{fmt(latest?.[keys[i]] ?? null)}</span>
                  </>
                }
              />
            ))}
          </div>
          <div className="px-1 pb-2">
            <ReactECharts option={option} style={{ height: 180 }} opts={{ renderer: "canvas" }} />
          </div>
        </>
      )}
    </Card>
  );
}
