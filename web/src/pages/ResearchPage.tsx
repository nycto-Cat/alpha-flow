/**
 * Research verification page (plan §8.2 P5 / §7).
 * Tabs: selection cases · factors · backtests.
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import { Badge, Banner, Button, Card, Drawer, Table, TBody, TD, TH, THead, TR } from "../components/ui";
import { accentAlpha, useThemeTokens } from "../styles/tokens";

type TabId = "cases" | "factors" | "backtests";

const TABS: { id: TabId; label: string }[] = [
  { id: "cases", label: "选股案例" },
  { id: "factors", label: "因子库" },
  { id: "backtests", label: "回测中心" },
];

type Completeness = {
  layers: Record<string, boolean>;
  filled: number;
  total: number;
  ratio: number;
  backtest_status: string;
};

type CaseItem = {
  id: string;
  symbol: string;
  stance: string;
  thesis: string;
  evidence_card_ids: string[];
  factor_ids: string[];
  backtest_id: string | null;
  risks: string[];
  data_asof: string | null;
  created_at: string | null;
  completeness: Completeness;
};

export function ResearchPage({
  initialCaseId,
  onCaseClosed,
}: {
  initialCaseId?: string | null;
  onCaseClosed?: () => void;
} = {}) {
  const [tab, setTab] = useState<TabId>("cases");
  const [error, setError] = useState<string | null>(null);
  const [openCaseId, setOpenCaseId] = useState<string | null>(initialCaseId || null);

  useEffect(() => {
    if (initialCaseId) {
      setTab("cases");
      setOpenCaseId(initialCaseId);
    }
  }, [initialCaseId]);

  return (
    <div className="mx-auto flex h-full max-w-7xl flex-col gap-4 px-1">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">研究验证</h1>
          <p className="mt-1 text-[13px] text-muted">
            选股证据链 · 因子 IC/ICIR/分层 · 回测净值与成交 · 与风控门禁联动
          </p>
        </div>
        <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              className={[
                "rounded-[6px] px-3 py-1.5 text-[12px] transition-colors duration-150",
                tab === t.id ? "bg-elevated text-accent" : "text-muted hover:text-ink",
              ].join(" ")}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      {error ? (
        <Banner tone="up">
          <span>{error}</span>
        </Banner>
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto">
        {tab === "cases" ? (
          <CasesTab
            onError={setError}
            openCaseId={openCaseId}
            onOpenCase={setOpenCaseId}
            onCloseCase={() => {
              setOpenCaseId(null);
              onCaseClosed?.();
            }}
          />
        ) : null}
        {tab === "factors" ? <FactorsTab onError={setError} /> : null}
        {tab === "backtests" ? <BacktestsTab onError={setError} /> : null}
      </div>
    </div>
  );
}

function ProgressRing({ ratio }: { ratio: number }) {
  const { tokens } = useThemeTokens();
  const r = 18;
  const c = 2 * Math.PI * r;
  const pct = Math.max(0, Math.min(1, ratio));
  const offset = c * (1 - pct);
  return (
    <svg width="44" height="44" viewBox="0 0 44 44" aria-label={`完整度 ${(pct * 100).toFixed(0)}%`}>
      <circle cx="22" cy="22" r={r} fill="none" stroke={tokens.border.line} strokeWidth="4" />
      <circle
        cx="22"
        cy="22"
        r={r}
        fill="none"
        stroke={tokens.accent}
        strokeWidth="4"
        strokeDasharray={c}
        strokeDashoffset={offset}
        strokeLinecap="round"
        transform="rotate(-90 22 22)"
        className="transition-[stroke-dashoffset] duration-500 ease-out"
      />
      <text
        x="22"
        y="26"
        textAnchor="middle"
        fontSize="10"
        fill={tokens.text.muted}
        fontFamily="IBM Plex Mono, monospace"
      >
        {Math.round(pct * 100)}
      </text>
    </svg>
  );
}

function CasesTab({
  onError,
  openCaseId,
  onOpenCase,
  onCloseCase,
}: {
  onError: (e: string | null) => void;
  openCaseId: string | null;
  onOpenCase: (id: string) => void;
  onCloseCase: () => void;
}) {
  const [items, setItems] = useState<CaseItem[]>([]);
  const [detail, setDetail] = useState<any | null>(null);

  const load = useCallback(async () => {
    const res = await fetch("/api/research/cases");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  useEffect(() => {
    if (!openCaseId) {
      setDetail(null);
      return;
    }
    void (async () => {
      const res = await fetch(`/api/research/cases/${openCaseId}`);
      if (!res.ok) throw new Error(await res.text());
      setDetail(await res.json());
    })().catch((e: Error) => onError(e.message));
  }, [openCaseId, onError]);

  return (
    <>
      <div className="space-y-2">
        {items.length === 0 ? (
          <p className="py-12 text-center text-[13px] text-muted">暂无选股案例。在会话中产出关注结论后会出现在此。</p>
        ) : (
          items.map((c, i) => (
            <button
              key={c.id}
              type="button"
              onClick={() => onOpenCase(c.id)}
              className="flex w-full items-center gap-4 rounded-[8px] border border-line bg-panel px-4 py-3 text-left transition-colors duration-150 hover:border-accent-dim"
              style={{ animationDelay: `${i * 40}ms` }}
            >
              <ProgressRing ratio={c.completeness?.ratio ?? 0} />
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Link
                    to={`/stock/${encodeURIComponent(c.symbol)}`}
                    className="font-mono text-[14px] text-accent hover:underline"
                    onClick={(e) => e.stopPropagation()}
                  >
                    {c.symbol}
                  </Link>
                  <Badge tone="accent">{c.stance}</Badge>
                  <Badge tone={c.backtest_id ? "fresh" : "muted"}>
                    {c.backtest_id ? "已回测" : "未回测"}
                  </Badge>
                </div>
                <p className="mt-1 line-clamp-2 text-[13px] text-muted">{c.thesis || "（无核心逻辑）"}</p>
              </div>
              <span className="text-[11px] text-muted">{c.created_at?.slice(0, 10)}</span>
            </button>
          ))
        )}
      </div>

      <Drawer
        open={!!openCaseId && !!detail}
        title={detail ? `证据链 · ${detail.symbol}` : "证据链"}
        onClose={onCloseCase}
        width={480}
      >
        {detail ? <CaseDrawerBody detail={detail} /> : null}
      </Drawer>
    </>
  );
}

function CaseDrawerBody({ detail }: { detail: any }) {
  const layers = detail.completeness?.layers || {};
  const sections: { key: string; title: string; ok: boolean; body: ReactNode }[] = [
    {
      key: "conclusion",
      title: "结论",
      ok: layers.conclusion,
      body: layers.conclusion ? (
        <p className="text-[14px] text-ink">
          <Badge tone="accent">{detail.stance}</Badge>{" "}
          <Link className="text-accent hover:underline" to={`/stock/${encodeURIComponent(detail.symbol)}`}>
            {detail.symbol}
          </Link>
        </p>
      ) : (
        <MissingHint label="结论立场" />
      ),
    },
    {
      key: "thesis",
      title: "逻辑",
      ok: layers.thesis,
      body: layers.thesis ? (
        <p className="whitespace-pre-wrap text-[13px] leading-relaxed text-ink">{detail.thesis}</p>
      ) : (
        <MissingHint label="核心逻辑" />
      ),
    },
    {
      key: "evidence_cards",
      title: "证据卡片",
      ok: layers.evidence_cards,
      body: layers.evidence_cards ? (
        <ul className="space-y-2">
          {(detail.evidence_cards || []).map((c: any) => (
            <li key={c.id} className="rounded-[6px] border border-line bg-elevated px-3 py-2 text-[12px]">
              {c.missing ? (
                <span className="text-muted">卡片 {c.id} 缺失</span>
              ) : (
                <>
                  <span className="text-accent">{c.title}</span>
                  <p className="mt-1 text-muted line-clamp-3">{(c.evidence || [])[0]}</p>
                </>
              )}
            </li>
          ))}
        </ul>
      ) : (
        <MissingHint label="分析卡片" />
      ),
    },
    {
      key: "factors",
      title: "因子",
      ok: layers.factors,
      body: layers.factors ? (
        <ul className="space-y-1">
          {(detail.factors || []).map((f: any) => (
            <li key={f.id} className="text-[13px] text-ink">
              {f.missing ? f.name : `${f.name} · ${f.status}`}
            </li>
          ))}
        </ul>
      ) : (
        <MissingHint label="支撑因子" />
      ),
    },
    {
      key: "backtest",
      title: "回测",
      ok: layers.backtest,
      body: layers.backtest ? (
        <p className="text-[13px] text-ink">
          {detail.backtest?.missing
            ? `回测 ${detail.backtest_id} 缺失`
            : `${detail.backtest?.name}（${detail.backtest?.start_date} → ${detail.backtest?.end_date}）`}
        </p>
      ) : (
        <MissingHint label="回测记录（未回测）" />
      ),
    },
    {
      key: "risks",
      title: "风险",
      ok: layers.risks,
      body: layers.risks ? (
        <ul className="list-disc space-y-1 pl-4 text-[13px] text-ink">
          {(detail.risks || []).map((r: string, i: number) => (
            <li key={i}>{r}</li>
          ))}
        </ul>
      ) : (
        <MissingHint label="风险揭示" />
      ),
    },
  ];

  return (
    <div className="space-y-4">
      {sections.map((s) => (
        <section
          key={s.key}
          className={[
            "rounded-[8px] border px-3 py-3",
            s.ok ? "border-line bg-elevated" : "border-line/60 bg-base opacity-70",
          ].join(" ")}
        >
          <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted">
            {s.title}
            {!s.ok ? <span className="ml-2 text-warn">缺失</span> : null}
          </h3>
          {s.body}
        </section>
      ))}
    </div>
  );
}

function MissingHint({ label }: { label: string }) {
  return <p className="text-[12px] text-muted">本环节缺失：{label}</p>;
}

function FactorsTab({ onError }: { onError: (e: string | null) => void }) {
  const { tokens, themeId } = useThemeTokens();
  const [items, setItems] = useState<any[]>([]);
  const [selected, setSelected] = useState<any | null>(null);

  const load = useCallback(async () => {
    const res = await fetch("/api/factors");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const openFactor = async (id: string) => {
    const res = await fetch(`/api/factors/${id}`);
    if (!res.ok) throw new Error(await res.text());
    setSelected(await res.json());
  };

  const statusTone = (s: string): "fresh" | "warn" | "muted" => {
    if (s === "valid") return "fresh";
    if (s === "decayed") return "warn";
    return "muted";
  };

  const latest = selected?.evaluations?.[0];
  const icOption = useMemo(() => {
    const series = latest?.ic_series || [];
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      grid: { left: 40, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: series.map((p: any) => p.date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          type: "line",
          data: series.map((p: any) => p.ic),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tokens.accent, width: 2 },
          areaStyle: { color: accentAlpha(tokens, 0.12) },
        },
      ],
    };
  }, [latest, tokens, themeId]);

  const layerOption = useMemo(() => {
    const layers = latest?.layer_annual || [];
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      grid: { left: 40, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: layers.map((_: number, i: number) => `L${i + 1}`),
        axisLabel: { color: tokens.text.muted },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted, formatter: (v: number) => `${(v * 100).toFixed(0)}%` },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          type: "bar",
          data: layers.map((v: number) => ({
            value: v,
            itemStyle: { color: v >= 0 ? tokens.down : tokens.up },
          })),
          barWidth: 28,
        },
      ],
    };
  }, [latest, tokens, themeId]);

  return (
    <div className="grid gap-4 lg:grid-cols-[1fr_1.2fr]">
      <div className="space-y-2">
        {items.length === 0 ? (
          <p className="py-12 text-center text-[13px] text-muted">暂无因子。可导入评估或等待因子评估任务写入。</p>
        ) : (
          items.map((f) => (
            <button
              key={f.id}
              type="button"
              onClick={() => void openFactor(f.id).catch((e: Error) => onError(e.message))}
              className={[
                "flex w-full items-center justify-between gap-3 rounded-[8px] border px-4 py-3 text-left transition-colors",
                selected?.id === f.id ? "border-accent-dim bg-elevated" : "border-line bg-panel hover:border-accent-dim",
              ].join(" ")}
            >
              <div>
                <div className="flex items-center gap-2">
                  <span className="text-[14px] text-ink">{f.name}</span>
                  <Badge tone={statusTone(f.status)}>{f.status_label || f.status}</Badge>
                </div>
                <p className="mt-1 text-[12px] text-muted">
                  {f.category} · {f.universe} · {f.frequency}
                </p>
              </div>
              <div className="text-right font-mono text-[12px] text-muted">
                <div>IC {f.latest_ic ?? "—"}</div>
                <div>ICIR {f.latest_icir ?? "—"}</div>
              </div>
            </button>
          ))
        )}
      </div>

      <div className="space-y-4">
        {!selected ? (
          <p className="py-16 text-center text-[13px] text-muted">选择因子查看 IC 时序与分层收益</p>
        ) : (
          <>
            <Card className="p-4">
              <h3 className="text-[13px] font-semibold text-ink">{selected.name} · IC 时序</h3>
              {latest?.ic_series?.length ? (
                <ReactECharts option={icOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              ) : (
                <p className="py-8 text-center text-[12px] text-muted">无 IC 序列</p>
              )}
            </Card>
            <Card className="p-4">
              <h3 className="text-[13px] font-semibold text-ink">分层年化收益</h3>
              {latest?.layer_annual?.length ? (
                <ReactECharts option={layerOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
              ) : (
                <p className="py-8 text-center text-[12px] text-muted">无分层数据</p>
              )}
            </Card>
            <Card className="p-0">
              <div className="border-b border-line px-4 py-3 text-[13px] font-semibold text-ink">评估历史</div>
              <Table>
                <THead>
                  <TR>
                    <TH>区间</TH>
                    <TH>IC</TH>
                    <TH>ICIR</TH>
                    <TH>胜率</TH>
                    <TH>多空夏普</TH>
                  </TR>
                </THead>
                <TBody>
                  {(selected.evaluations || []).map((e: any) => (
                    <TR key={e.id}>
                      <TD className="font-mono text-[11px]">
                        {e.start_date}→{e.end_date}
                      </TD>
                      <TD>{e.ic}</TD>
                      <TD>{e.icir}</TD>
                      <TD>{e.ic_win_rate}</TD>
                      <TD>{e.long_short_sharpe}</TD>
                    </TR>
                  ))}
                </TBody>
              </Table>
            </Card>
          </>
        )}
      </div>
    </div>
  );
}

function BacktestsTab({ onError }: { onError: (e: string | null) => void }) {
  const { tokens, themeId } = useThemeTokens();
  const [items, setItems] = useState<any[]>([]);
  const [selected, setSelected] = useState<any | null>(null);
  const [importing, setImporting] = useState(false);

  const load = useCallback(async () => {
    const res = await fetch("/api/backtests");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const openBt = async (id: string) => {
    const res = await fetch(`/api/backtests/${id}`);
    if (!res.ok) throw new Error(await res.text());
    setSelected(await res.json());
  };

  const importSample = async () => {
    setImporting(true);
    try {
      const res = await fetch("/api/backtests/import", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: "动量样例回测",
          description: "外部导入样例（qlib 接入前）",
          start_date: "2023-01-01",
          end_date: "2024-12-31",
          universe: "CSI300",
          result: {
            annual_return: 0.18,
            sharpe: 1.35,
            max_drawdown: -0.12,
            win_rate: 0.56,
            profit_loss_ratio: 1.4,
            turnover: 2.1,
          },
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      await load();
      setSelected(data);
    } finally {
      setImporting(false);
    }
  };

  const equityOption = useMemo(() => {
    const eq = selected?.equity || [];
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      grid: { left: 44, right: 16, top: 28, bottom: 32 },
      tooltip: { trigger: "axis" },
      legend: { data: ["净值", "回撤"], textStyle: { color: tokens.text.muted }, top: 0 },
      xAxis: {
        type: "category",
        data: eq.map((p: any) => p.date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: [
        {
          type: "value",
          name: "净值",
          axisLabel: { color: tokens.text.muted },
          splitLine: { lineStyle: { color: tokens.border.line } },
        },
        {
          type: "value",
          name: "回撤",
          max: 0,
          axisLabel: { color: tokens.text.muted, formatter: (v: number) => `${(v * 100).toFixed(0)}%` },
          splitLine: { show: false },
        },
      ],
      series: [
        {
          name: "净值",
          type: "line",
          data: eq.map((p: any) => p.equity),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tokens.accent, width: 2 },
        },
        {
          name: "回撤",
          type: "line",
          yAxisIndex: 1,
          data: eq.map((p: any) => p.drawdown),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tokens.up, width: 1 },
          areaStyle: { color: accentAlpha({ ...tokens, accent: tokens.up }, 0.22) },
        },
      ],
    };
  }, [selected, tokens, themeId]);

  const heatOption = useMemo(() => {
    const monthly = selected?.monthly_returns || {};
    const years = Object.keys(monthly).sort();
    const months = ["1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11", "12"];
    const data: [number, number, number][] = [];
    years.forEach((y, yi) => {
      const arr = monthly[y] || [];
      arr.forEach((v: number, mi: number) => {
        data.push([mi, yi, Number(v)]);
      });
    });
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      tooltip: {
        formatter: (p: any) => `${years[p.value[1]]}-${p.value[0] + 1}: ${(p.value[2] * 100).toFixed(1)}%`,
      },
      grid: { left: 48, right: 16, top: 8, bottom: 28 },
      xAxis: {
        type: "category",
        data: months,
        axisLabel: { color: tokens.text.muted },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "category",
        data: years,
        axisLabel: { color: tokens.text.muted },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      visualMap: {
        min: -0.05,
        max: 0.05,
        calculable: false,
        orient: "horizontal",
        left: "center",
        bottom: 0,
        inRange: { color: [tokens.up, tokens.bg.elevated, tokens.down] },
        textStyle: { color: tokens.text.muted },
        show: false,
      },
      series: [
        {
          type: "heatmap",
          data,
          label: {
            show: true,
            formatter: (p: any) => `${(p.value[2] * 100).toFixed(0)}`,
            color: tokens.text.primary,
            fontSize: 10,
          },
        },
      ],
    };
  }, [selected, tokens, themeId]);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <p className="text-[13px] text-muted">列表展示年化 / 夏普 / 最大回撤；详情含净值、回撤阴影、月度热力与成交。</p>
        <Button size="sm" disabled={importing} onClick={() => void importSample().catch((e: Error) => onError(e.message))}>
          {importing ? "导入中…" : "导入回测结果"}
        </Button>
      </div>

      <div className="grid gap-4 lg:grid-cols-[1fr_1.4fr]">
        <div className="space-y-2">
          {items.map((b) => (
            <button
              key={b.id}
              type="button"
              onClick={() => void openBt(b.id).catch((e: Error) => onError(e.message))}
              className={[
                "flex w-full flex-col gap-1 rounded-[8px] border px-4 py-3 text-left",
                selected?.id === b.id ? "border-accent-dim bg-elevated" : "border-line bg-panel hover:border-accent-dim",
              ].join(" ")}
            >
              <span className="text-[14px] text-ink">{b.name}</span>
              <span className="text-[11px] text-muted">
                {b.start_date} → {b.end_date} · {b.universe}
              </span>
              <div className="mt-1 flex flex-wrap gap-2">
                <Badge tone="accent">年化 {((b.metrics?.annual_return ?? 0) * 100).toFixed(1)}%</Badge>
                <Badge tone="info">夏普 {b.metrics?.sharpe ?? "—"}</Badge>
                <Badge tone="up">回撤 {((b.metrics?.max_drawdown ?? 0) * 100).toFixed(1)}%</Badge>
              </div>
            </button>
          ))}
          {items.length === 0 ? (
            <p className="py-10 text-center text-[13px] text-muted">暂无回测，点击右上角导入样例。</p>
          ) : null}
        </div>

        <div className="space-y-4">
          {!selected ? (
            <p className="py-16 text-center text-[13px] text-muted">选择回测查看详情</p>
          ) : (
            <>
              <Card className="p-4">
                <h3 className="text-[13px] font-semibold text-ink">净值曲线 · 回撤阴影</h3>
                <ReactECharts option={equityOption} style={{ height: 260 }} opts={{ renderer: "canvas" }} />
              </Card>
              <Card className="p-4">
                <h3 className="mb-2 text-[13px] font-semibold text-ink">指标</h3>
                <div className="grid grid-cols-3 gap-2 text-[12px]">
                  {[
                    ["年化", `${((selected.metrics?.annual_return ?? 0) * 100).toFixed(2)}%`],
                    ["夏普", selected.metrics?.sharpe],
                    ["最大回撤", `${((selected.metrics?.max_drawdown ?? 0) * 100).toFixed(2)}%`],
                    ["胜率", selected.metrics?.win_rate],
                    ["盈亏比", selected.metrics?.profit_loss_ratio],
                    ["换手", selected.metrics?.turnover],
                  ].map(([k, v]) => (
                    <div key={String(k)} className="rounded-[6px] border border-line bg-elevated px-2 py-2">
                      <div className="text-muted">{k}</div>
                      <div className="font-mono text-ink">{String(v)}</div>
                    </div>
                  ))}
                </div>
              </Card>
              <Card className="p-4">
                <h3 className="text-[13px] font-semibold text-ink">月度收益热力</h3>
                <ReactECharts option={heatOption} style={{ height: 180 }} opts={{ renderer: "canvas" }} />
              </Card>
              <Card className="p-0">
                <div className="border-b border-line px-4 py-3 text-[13px] font-semibold text-ink">成交明细</div>
                <Table>
                  <THead>
                    <TR>
                      <TH>日期</TH>
                      <TH>标的</TH>
                      <TH>方向</TH>
                      <TH>数量</TH>
                      <TH>价格</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {(selected.trades || []).map((t: any) => (
                      <TR key={t.id}>
                        <TD className="font-mono text-[11px]">{t.date}</TD>
                        <TD>{t.symbol}</TD>
                        <TD>{t.side}</TD>
                        <TD>{t.quantity}</TD>
                        <TD>{t.price}</TD>
                      </TR>
                    ))}
                  </TBody>
                </Table>
              </Card>
              <div className="grid gap-3 md:grid-cols-2">
                <Card className="p-3">
                  <h4 className="mb-2 text-[12px] text-muted">关联因子</h4>
                  {(selected.factors || []).length === 0 ? (
                    <p className="text-[12px] text-muted">无</p>
                  ) : (
                    <ul className="space-y-1 text-[13px] text-ink">
                      {selected.factors.map((f: any) => (
                        <li key={f.id}>{f.missing ? f.id : f.name}</li>
                      ))}
                    </ul>
                  )}
                </Card>
                <Card className="p-3">
                  <h4 className="mb-2 text-[12px] text-muted">关联选股案例</h4>
                  {(selected.selection_cases || []).length === 0 ? (
                    <p className="text-[12px] text-muted">无</p>
                  ) : (
                    <ul className="space-y-1 text-[13px] text-ink">
                      {selected.selection_cases.map((c: any) => (
                        <li key={c.id}>
                          <Link
                            className="text-accent hover:underline"
                            to={`/stock/${encodeURIComponent(c.symbol)}`}
                          >
                            {c.symbol}
                          </Link>{" "}
                          · {c.stance}
                        </li>
                      ))}
                    </ul>
                  )}
                </Card>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}
