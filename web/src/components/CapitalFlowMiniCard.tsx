/**
 * 个股全景 · 资金流详情区块
 * 时间范围联动柱状净流入 + 累计曲线；真实/估算口径标注
 */
import { useEffect, useMemo, useState } from "react";
import ReactECharts from "echarts-for-react";
import { Badge, Card, CardHeader } from "./ui";
import { useThemeTokens } from "../styles/tokens";

type FlowItem = {
  trade_date: string;
  net_inflow: number;
  method: string;
  main_net_inflow?: number | null;
  est_net_inflow?: number | null;
};

type FlowSummary = {
  net_5d?: number | null;
  net_20d?: number | null;
  streak?: number;
  streak_direction?: "inflow" | "outflow" | null;
  method_label?: string;
  latest_method?: string;
};

type RangeId = "1M" | "3M" | "6M" | "1Y";

const RANGE_OPTS: { id: RangeId; label: string; days: number }[] = [
  { id: "1M", label: "近1月", days: 22 },
  { id: "3M", label: "近3月", days: 66 },
  { id: "6M", label: "近6月", days: 132 },
  { id: "1Y", label: "近1年", days: 250 },
];

function fmtYi(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  const yi = v / 1e8;
  const abs = Math.abs(yi);
  if (abs >= 100) return `${yi.toFixed(0)}亿`;
  if (abs >= 1) return `${yi.toFixed(2)}亿`;
  return `${(v / 1e4).toFixed(0)}万`;
}

function methodName(m: string): string {
  if (m === "estimate") return "量价估算";
  if (m === "real_ths") return "同花顺";
  if (m === "real_em") return "东财";
  return m || "—";
}

export function CapitalFlowMiniCard({ symbol }: { symbol: string }) {
  const { tokens } = useThemeTokens();
  const [range, setRange] = useState<RangeId>("1M");
  const [view, setView] = useState<"bar" | "cum">("bar");
  const [items, setItems] = useState<FlowItem[]>([]);
  const [summary, setSummary] = useState<FlowSummary | null>(null);
  const [hasEstimate, setHasEstimate] = useState(false);
  const [asof, setAsof] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const days = RANGE_OPTS.find((r) => r.id === range)?.days ?? 22;

  useEffect(() => {
    const code = (symbol || "").replace(/\D/g, "").slice(-6);
    if (!code) return;
    let cancelled = false;
    setLoading(true);
    (async () => {
      try {
        const r = await fetch(
          `/api/capital/flow?scope=stock&key=${encodeURIComponent(code)}&days=${days}`,
        );
        const data = await r.json();
        if (cancelled) return;
        setItems((data.items || []) as FlowItem[]);
        setSummary((data.summary || null) as FlowSummary | null);
        setHasEstimate(Boolean(data.has_estimate));
        setAsof(data.data_asof || null);
        setError(null);
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setLoading(false);
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [symbol, days]);

  const option = useMemo(() => {
    const dates = items.map((x) => x.trade_date.slice(5));
    const values = items.map((x) => x.net_inflow / 1e8);
    let cum = 0;
    const cumVals = values.map((v) => {
      cum += v;
      return cum;
    });
    const barSeries = {
      name: "日净流入",
      type: "bar" as const,
      data: values.map((v, i) => {
        const row = items[i];
        const isEst = row?.method === "estimate";
        return {
          value: v,
          itemStyle: {
            color: v >= 0 ? tokens.up : tokens.down,
            opacity: isEst ? 0.55 : 1,
          },
        };
      }),
      barMaxWidth: 10,
      yAxisIndex: 0,
    };
    const lineSeries = {
      name: "累计净流入",
      type: "line" as const,
      data: cumVals,
      showSymbol: false,
      smooth: 0.15,
      lineStyle: { width: 1.8, color: tokens.accent },
      itemStyle: { color: tokens.accent },
      yAxisIndex: view === "cum" ? 0 : 1,
    };

    return {
      tooltip: {
        trigger: "axis",
        formatter: (params: { seriesName: string; value: number; dataIndex: number }[]) => {
          if (!params?.length) return "";
          const idx = params[0].dataIndex;
          const row = items[idx];
          const m = methodName(row?.method || "");
          const main =
            row?.main_net_inflow != null ? `<br/>大单净额 ${(row.main_net_inflow / 1e8).toFixed(3)} 亿` : "";
          const lines = params
            .map((p) => `${p.seriesName} ${Number(p.value).toFixed(3)} 亿`)
            .join("<br/>");
          return `${row?.trade_date || ""}<br/>${lines}<br/>口径 ${m}${main}`;
        },
      },
      legend: {
        data: view === "bar" ? ["日净流入", "累计净流入"] : ["累计净流入"],
        textStyle: { color: tokens.text.muted, fontSize: 10 },
        top: 0,
      },
      grid: { left: 44, right: view === "bar" ? 44 : 16, top: 28, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: tokens.text.muted, fontSize: 9, interval: 45 },
        axisTick: { show: false },
      },
      yAxis:
        view === "bar"
          ? [
              {
                type: "value",
                name: "日(亿)",
                nameTextStyle: { color: tokens.text.muted, fontSize: 10 },
                axisLabel: { color: tokens.text.muted, fontSize: 9 },
                splitLine: { lineStyle: { color: tokens.border.line, opacity: 0.35 } },
              },
              {
                type: "value",
                name: "累计(亿)",
                nameTextStyle: { color: tokens.text.muted, fontSize: 10 },
                axisLabel: { color: tokens.text.muted, fontSize: 9 },
                splitLine: { show: false },
              },
            ]
          : [
              {
                type: "value",
                name: "累计(亿)",
                nameTextStyle: { color: tokens.text.muted, fontSize: 10 },
                axisLabel: { color: tokens.text.muted, fontSize: 9 },
                splitLine: { lineStyle: { color: tokens.border.line, opacity: 0.35 } },
              },
            ],
      series: view === "bar" ? [barSeries, lineSeries] : [lineSeries],
    };
  }, [items, tokens, view]);

  const streakText = (() => {
    const n = summary?.streak || 0;
    if (!n) return "—";
    const dir = summary?.streak_direction === "inflow" ? "流入" : "流出";
    return `连续${dir} ${n} 日`;
  })();

  return (
    <Card className="hover:border-line">
      <CardHeader
        title="资金流向"
        subtitle={asof ? `截至 ${asof}` : "个股资金流"}
        action={
          <div className="flex flex-wrap items-center gap-1">
            {RANGE_OPTS.map((r) => (
              <button
                key={r.id}
                type="button"
                onClick={() => setRange(r.id)}
                className={[
                  "rounded px-1.5 py-0.5 text-[11px]",
                  range === r.id
                    ? "bg-accent/20 text-accent"
                    : "text-muted hover:bg-elevated hover:text-ink",
                ].join(" ")}
              >
                {r.label}
              </button>
            ))}
            <button
              type="button"
              onClick={() => setView((v) => (v === "bar" ? "cum" : "bar"))}
              className="ml-1 rounded px-1.5 py-0.5 text-[11px] text-muted hover:bg-elevated hover:text-ink"
              title="切换柱状/累计视图"
            >
              {view === "bar" ? "累计视图" : "柱状视图"}
            </button>
            {summary?.method_label === "真实" ? (
              <Badge tone="info">真实</Badge>
            ) : (
              <Badge tone="muted" title="量价估算，非主力净流入">
                量价估算
              </Badge>
            )}
            {hasEstimate && summary?.method_label === "真实" ? (
              <Badge tone="muted">含估算日</Badge>
            ) : null}
          </div>
        }
      />

      <div className="grid grid-cols-3 gap-2 border-b border-line px-4 py-2 text-[12px]">
        <div>
          <div className="text-muted">近5日净流入</div>
          <div
            className={[
              "font-num font-medium",
              (summary?.net_5d || 0) >= 0 ? "text-up" : "text-down",
            ].join(" ")}
          >
            {fmtYi(summary?.net_5d)}
          </div>
        </div>
        <div>
          <div className="text-muted">近20日净流入</div>
          <div
            className={[
              "font-num font-medium",
              (summary?.net_20d || 0) >= 0 ? "text-up" : "text-down",
            ].join(" ")}
          >
            {fmtYi(summary?.net_20d)}
          </div>
        </div>
        <div>
          <div className="text-muted">连续天数</div>
          <div className="font-medium text-ink">{streakText}</div>
        </div>
      </div>

      {error ? (
        <p className="px-4 py-3 text-[12px] text-muted">{error}</p>
      ) : loading ? (
        <p className="px-4 py-6 text-center text-[12px] text-muted">加载中…</p>
      ) : items.length === 0 ? (
        <p className="px-4 py-6 text-center text-[12px] text-muted">暂无资金流归档</p>
      ) : (
        <>
          <ReactECharts
            option={option}
            style={{ height: 220, width: "100%" }}
            opts={{ renderer: "canvas" }}
          />
          <p className="border-t border-line px-4 py-2 text-[11px] text-muted">
            图例：实心柱=真实源；半透明柱=量价估算。真实源 tooltip 可显示大单净额。
            {hasEstimate ? " 估算≠主力净流入。" : ""}
          </p>
        </>
      )}
    </Card>
  );
}
