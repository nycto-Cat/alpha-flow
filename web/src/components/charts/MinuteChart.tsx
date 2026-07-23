/**
 * A-share standard minute (分时) chart — Baidu / 同花顺 style.
 * Price + VWAP avg lines, prev-close anchored Y, session X, volume sub-pane.
 */
import { useMemo } from "react";
import ReactECharts from "echarts-for-react";
import { type DesignTokens, useThemeTokens } from "../../styles/tokens";

export type MinuteBar = {
  date: string;
  time?: string | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  close: number;
  volume: number;
  avg?: number | null;
  amount?: number | null;
};

export type MinuteChartProps = {
  bars: MinuteBar[];
  prevClose?: number | null;
  mode?: "minute" | "minute5d";
  height?: number;
  dataAsOf?: string | null;
};

const KEY_TICKS_1D = new Set(["09:30", "10:30", "11:30", "13:01", "14:00", "15:00"]);

function hexAlpha(hex: string, alpha: number): string {
  const h = hex.replace("#", "");
  if (h.length !== 6) return hex;
  const r = parseInt(h.slice(0, 2), 16);
  const g = parseInt(h.slice(2, 4), 16);
  const b = parseInt(h.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}

function hhmmOf(bar: MinuteBar): string {
  if (bar.time && /^\d{2}:\d{2}$/.test(bar.time)) return bar.time;
  const d = String(bar.date || "");
  if (d.length >= 16 && d[10] === " ") return d.slice(11, 16);
  if (/^\d{4}$/.test(d)) return `${d.slice(0, 2)}:${d.slice(2)}`;
  const m = d.match(/(\d{2}:\d{2})/);
  return m ? m[1] : d.slice(-5);
}

function dayOf(bar: MinuteBar): string {
  const d = String(bar.date || "");
  if (d.length >= 10 && d[4] === "-") return d.slice(0, 10);
  if (/^\d{8}/.test(d)) return `${d.slice(0, 4)}-${d.slice(4, 6)}-${d.slice(6, 8)}`;
  return d.slice(0, 10);
}

function labelOf(bar: MinuteBar, mode: "minute" | "minute5d"): string {
  const t = hhmmOf(bar);
  if (mode === "minute") return t;
  const day = dayOf(bar);
  return `${day.slice(5)} ${t}`;
}

function tickLabel(bar: MinuteBar, mode: "minute" | "minute5d", idx: number, bars: MinuteBar[]): string {
  const t = hhmmOf(bar);
  if (mode === "minute") {
    if (t === "11:30") return "11:30/13:00";
    if (t === "13:01") return ""; // lunch spliced onto 11:30
    if (KEY_TICKS_1D.has(t)) return t === "13:01" ? "" : t;
    return "";
  }
  // 五日：每日开盘/午休拼接/收盘
  const day = dayOf(bar);
  const prevDay = idx > 0 ? dayOf(bars[idx - 1]) : "";
  if (day !== prevDay && t === "09:30") return day.slice(5);
  if (t === "11:30") return "11:30";
  if (t === "15:00") return "15:00";
  return "";
}

function dayPalette(t: DesignTokens): string[] {
  return [
    t.up,
    t.info,
    t.accent,
    t.warn,
    t.down,
  ];
}

export function MinuteChart({
  bars,
  prevClose,
  mode = "minute",
  height = 360,
}: MinuteChartProps) {
  const { tokens, themeId } = useThemeTokens();

  const option = useMemo(() => {
    if (!bars.length) return null;

    const closes = bars.map((b) => Number(b.close));
    const avgs = bars.map((b) => {
      const a = b.avg;
      return a == null || Number.isNaN(Number(a)) ? Number(b.close) : Number(a);
    });
    const vols = bars.map((b) => Number(b.volume) || 0);
    const cats = bars.map((b) => labelOf(b, mode));

    const pc =
      prevClose != null && Number.isFinite(prevClose) && prevClose > 0
        ? Number(prevClose)
        : closes[0] ?? 0;

    let maxDev = 0.01;
    for (const p of closes) {
      if (!Number.isFinite(p) || pc <= 0) continue;
      maxDev = Math.max(maxDev, Math.abs(p / pc - 1));
    }
    // pad a little so line doesn't hug edge
    maxDev = Math.max(maxDev * 1.08, 0.005);
    const yMin = pc * (1 - maxDev);
    const yMax = pc * (1 + maxDev);

    const last = closes[closes.length - 1] ?? pc;
    const priceColor = last >= pc ? tokens.up : tokens.down;
    const areaTop = hexAlpha(priceColor, 0.28);
    const areaBot = hexAlpha(priceColor, 0.02);

    const volColors = vols.map((_, i) => {
      if (i === 0) return closes[0] >= pc ? tokens.up : tokens.down;
      const cur = closes[i];
      const prev = closes[i - 1];
      if (cur > prev) return tokens.up;
      if (cur < prev) return tokens.down;
      return tokens.text.muted;
    });

    const days = bars.map(dayOf);
    const uniqueDays = [...new Set(days)];
    const palette = dayPalette(tokens);
    const priceByDay =
      mode === "minute5d"
        ? uniqueDays.map((d, di) => ({
            name: d.slice(5),
            type: "line" as const,
            data: closes.map((c, i) => (days[i] === d ? c : null)),
            showSymbol: false,
            connectNulls: false,
            lineStyle: { width: 1.4, color: palette[di % palette.length] },
            itemStyle: { color: palette[di % palette.length] },
            z: 3,
          }))
        : [
            {
              name: "最新价",
              type: "line" as const,
              data: closes,
              showSymbol: false,
              lineStyle: { width: 1.5, color: priceColor },
              itemStyle: { color: priceColor },
              areaStyle: {
                color: {
                  type: "linear",
                  x: 0,
                  y: 0,
                  x2: 0,
                  y2: 1,
                  colorStops: [
                    { offset: 0, color: areaTop },
                    { offset: 1, color: areaBot },
                  ],
                },
              },
              markLine: {
                silent: true,
                symbol: "none",
                label: {
                  show: true,
                  position: "insideEndTop",
                  formatter: () => `昨收 ${pc.toFixed(2)}`,
                  color: tokens.text.muted,
                  fontSize: 10,
                },
                lineStyle: {
                  type: "dashed",
                  color: tokens.text.muted,
                  width: 1,
                  opacity: 0.85,
                },
                data: [{ yAxis: pc }],
              },
              z: 3,
            },
          ];

    const avgSeries = {
      name: "均价",
      type: "line" as const,
      data: avgs,
      showSymbol: false,
      lineStyle: { width: 1.2, color: tokens.accent },
      itemStyle: { color: tokens.accent },
      z: 4,
    };

    // 五日：昨收虚线挂在第一条价线上
    if (mode === "minute5d" && priceByDay[0]) {
      (priceByDay[0] as { markLine?: unknown }).markLine = {
        silent: true,
        symbol: "none",
        label: {
          show: true,
          position: "insideEndTop",
          formatter: () => `昨收 ${pc.toFixed(2)}`,
          color: tokens.text.muted,
          fontSize: 10,
        },
        lineStyle: {
          type: "dashed",
          color: tokens.text.muted,
          width: 1,
          opacity: 0.85,
        },
        data: [{ yAxis: pc }],
      };
    }

    const mainH = 64;
    const volH = Math.round(mainH / 4); // ≈1/4 of main
    const volTop = mainH + 8;

    return {
      backgroundColor: "transparent",
      animation: false,
      axisPointer: { link: [{ xAxisIndex: "all" }] },
      tooltip: {
        trigger: "axis",
        axisPointer: { type: "cross", link: [{ xAxisIndex: "all" }] },
        backgroundColor: tokens.bg.elevated,
        borderColor: tokens.border.line,
        textStyle: { color: tokens.text.primary, fontSize: 12 },
        formatter: (params: unknown) => {
          const list = Array.isArray(params) ? params : [params];
          const idx = (list[0] as { dataIndex?: number })?.dataIndex ?? 0;
          const bar = bars[idx];
          if (!bar) return "";
          const price = closes[idx];
          const avg = avgs[idx];
          const vol = vols[idx];
          const chg = pc > 0 ? ((price - pc) / pc) * 100 : 0;
          const chgColor = chg >= 0 ? tokens.up : tokens.down;
          const timeLabel =
            mode === "minute5d" ? `${dayOf(bar)} ${hhmmOf(bar)}` : hhmmOf(bar);
          return [
            `<div style="font-weight:600;margin-bottom:4px">${timeLabel}</div>`,
            `最新价 <b style="color:${chgColor}">${price.toFixed(2)}</b>`,
            `均价 <span style="color:${tokens.accent}">${avg.toFixed(2)}</span>`,
            `涨跌幅 <b style="color:${chgColor}">${chg >= 0 ? "+" : ""}${chg.toFixed(2)}%</b>`,
            `成交量 ${formatVol(vol)}`,
          ].join("<br/>");
        },
      },
      legend: {
        show: mode === "minute5d",
        data: uniqueDays.map((d) => d.slice(5)),
        textStyle: { color: tokens.text.muted, fontSize: 10 },
        top: 0,
        right: 8,
      },
      grid: [
        {
          left: 56,
          right: 52,
          top: mode === "minute5d" ? 28 : 16,
          height: `${mainH}%`,
        },
        {
          left: 56,
          right: 52,
          top: `${volTop}%`,
          height: `${volH}%`,
        },
      ],
      xAxis: [
        {
          type: "category",
          data: cats,
          boundaryGap: false,
          axisLine: { lineStyle: { color: tokens.border.line } },
          axisTick: { show: false },
          axisLabel: {
            color: tokens.text.muted,
            fontSize: 10,
            interval: 0,
            formatter: (_: string, idx: number) => tickLabel(bars[idx], mode, idx, bars),
          },
          splitLine: { show: false },
        },
        {
          type: "category",
          gridIndex: 1,
          data: cats,
          boundaryGap: false,
          axisLine: { lineStyle: { color: tokens.border.line } },
          axisTick: { show: false },
          axisLabel: { show: false },
          splitLine: { show: false },
        },
      ],
      yAxis: [
        {
          type: "value",
          min: yMin,
          max: yMax,
          scale: false,
          splitNumber: 4,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            color: tokens.text.muted,
            fontSize: 10,
            formatter: (v: number) => v.toFixed(2),
          },
          splitLine: {
            lineStyle: { color: tokens.border.line, opacity: 0.45 },
          },
        },
        {
          type: "value",
          min: yMin,
          max: yMax,
          scale: false,
          splitNumber: 4,
          axisLine: { show: false },
          axisTick: { show: false },
          axisLabel: {
            color: tokens.text.muted,
            fontSize: 10,
            formatter: (v: number) => {
              if (pc <= 0) return "";
              const pct = ((v - pc) / pc) * 100;
              return `${pct >= 0 ? "+" : ""}${pct.toFixed(2)}%`;
            },
          },
          splitLine: { show: false },
        },
        {
          type: "value",
          gridIndex: 1,
          scale: true,
          splitNumber: 2,
          axisLabel: { show: false },
          axisLine: { show: false },
          axisTick: { show: false },
          splitLine: { show: false },
        },
      ],
      series: [
        ...priceByDay.map((s) => ({ ...s, yAxisIndex: 0 })),
        { ...avgSeries, yAxisIndex: 0 },
        // invisible series bound to right axis so % labels stay synced
        {
          name: "_pct_axis",
          type: "line",
          data: closes,
          showSymbol: false,
          lineStyle: { width: 0, opacity: 0 },
          yAxisIndex: 1,
          tooltip: { show: false },
          silent: true,
          z: 0,
        },
        {
          name: "成交量",
          type: "bar",
          xAxisIndex: 1,
          yAxisIndex: 2,
          data: vols.map((v, i) => ({
            value: v,
            itemStyle: { color: volColors[i] },
          })),
          barWidth: mode === "minute5d" ? "60%" : "50%",
          z: 2,
        },
      ],
    };
  }, [bars, prevClose, mode, tokens, themeId]);

  if (!option) {
    return (
      <div className="flex h-[360px] items-center justify-center text-[13px] text-muted">
        分时暂无数据
      </div>
    );
  }

  return (
    <ReactECharts
      option={option}
      style={{ height }}
      opts={{ renderer: "canvas" }}
      notMerge
      lazyUpdate
    />
  );
}

function formatVol(v: number): string {
  if (!Number.isFinite(v)) return "—";
  if (v >= 1e8) return `${(v / 1e8).toFixed(2)}亿`;
  if (v >= 1e4) return `${(v / 1e4).toFixed(2)}万`;
  return String(Math.round(v));
}
