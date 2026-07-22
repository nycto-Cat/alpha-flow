/**
 * Stock panorama — /stock/:symbol
 * Aggregates quote, kline+MA, MACD/KDJ/BOLL, financials, cards, cases, graph, news.
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import {
  Badge,
  Button,
  Card,
  CardHeader,
  DemoDataBanner,
} from "../components/ui";
import { formatDataAsOf } from "../lib/dataAsOf";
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

export function StockPage() {
  const { symbol: raw = "" } = useParams();
  const symbol = raw;
  const navigate = useNavigate();
  const { tokens, themeId } = useThemeTokens();
  const [ov, setOv] = useState<Overview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [klineSource, setKlineSource] = useState<"live" | "qlib">("live");

  const load = useCallback(async () => {
    if (!symbol) return;
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({ kline_source: klineSource });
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
  }, [symbol, klineSource]);

  useEffect(() => {
    void load();
  }, [load]);

  const q = (ov?.quote?.data || {}) as Record<string, unknown>;
  const name = ov?.name || (q.name as string) || "";
  const last = q.last as number | undefined;
  const chg = q.change_pct as number | undefined;
  const up = (chg ?? 0) >= 0;
  const qSrc = ov?.quote?.source;
  const qAsOf = ov?.quote?.data_asof;
  const demo = Boolean(qSrc?.startsWith("alphaflow.demo"));

  const bars = ((ov?.kline?.data as { bars?: Array<Record<string, number | string>> })?.bars ||
    []) as Array<{
    date: string;
    open: number;
    close: number;
    low: number;
    high: number;
    volume: number;
  }>;
  const kdata = ov?.kline?.data as
    | {
        ma5?: (number | null)[];
        ma10?: (number | null)[];
        ma20?: (number | null)[];
      }
    | undefined;
  const series = ov?.indicators?.series || ov?.kline?.indicators;

  const candleOption = useMemo(() => {
    const dates = bars.map((b) => b.date);
    const ohlc = bars.map((b) => [b.open, b.close, b.low, b.high]);
    const vols = bars.map((b) => b.volume);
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
        { type: "inside", xAxisIndex: [0, 1], start: 60, end: 100 },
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
          data: kdata?.ma5 || [],
          showSymbol: false,
          lineStyle: { width: 1, color: tokens.accent },
        },
        {
          name: "MA10",
          type: "line",
          data: kdata?.ma10 || [],
          showSymbol: false,
          lineStyle: { width: 1, color: tokens.info },
        },
        {
          name: "MA20",
          type: "line",
          data: kdata?.ma20 || [],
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
              const b = bars[p.dataIndex];
              if (!b) return tokens.border.line;
              return b.close >= b.open ? tokens.up : tokens.down;
            },
          },
        },
      ],
    };
  }, [bars, kdata, tokens, themeId]);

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

  const addWatch = async () => {
    await fetch("/api/memory/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, name: name || undefined }),
    });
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

  return (
    <div className="mx-auto max-w-[1440px] space-y-4">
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
              value={
                chg == null ? "—" : `${chg >= 0 ? "+" : ""}${fmt(chg)}%`
              }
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
          <Button variant="secondary" size="sm" onClick={() => void addWatch()}>
            加自选
          </Button>
          <Button size="sm" onClick={startAnalysis}>
            发起分析
          </Button>
        </div>
      </div>

      {demo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      <div className="grid gap-4 xl:grid-cols-[1fr_320px]">
        <div className="space-y-4">
          {/* K-line */}
          <Card className="hover:border-line">
            <CardHeader
              title="日 K · MA5/10/20"
              subtitle={ov?.kline?.source || "query_kline"}
              action={
                <div className="flex items-center gap-1.5">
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
                  <SourceBadge source={ov?.kline?.source} />
                  <Badge tone="muted">{formatDataAsOf(ov?.kline?.data_asof)}</Badge>
                </div>
              }
            />
            {bars.length === 0 ? (
              <EmptyBlock
                hint={
                  ov?.kline?.error
                    ? String(ov.kline.error)
                    : ov?.kline?.summary
                      ? String(ov.kline.summary)
                      : "K 线暂无数据"
                }
              />
            ) : (
              <div className="px-2 pb-2">
                <ReactECharts option={candleOption} style={{ height: 360 }} opts={{ renderer: "canvas" }} />
              </div>
            )}
          </Card>

          {/* Indicators */}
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
                  ] as [string, unknown, string][]
                ).map(([label, val, hint]) => (
                  <div key={label} title={hint}>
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
            <CardHeader title="图谱关联" subtitle="行业 / 供应链" />
            {nodes.length === 0 ? (
              <EmptyBlock hint={ov?.graph?.unavailable_hint || "图谱暂无关联实体"} />
            ) : (
              <ul className="flex flex-wrap gap-1.5 px-4 py-3">
                {nodes.slice(0, 24).map((n) => (
                  <Badge key={String(n.id || n.name)} tone="muted" title={String(n.label || n.type || "")}>
                    {String(n.name || n.id)}
                  </Badge>
                ))}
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
                      {String(n.published_at || "").slice(0, 19)}
                    </p>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </aside>
      </div>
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
