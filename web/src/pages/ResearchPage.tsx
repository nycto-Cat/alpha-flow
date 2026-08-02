/**
 * Research verification page (plan §8.2 P5 / §7).
 * Tabs: selection cases · factors · backtests.
 */
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import { Badge, Banner, Button, Card, Drawer, Table, TBody, TD, TH, THead, TR } from "../components/ui";
import { Pagination, readStoredPageSize } from "../components/Pagination";
import { formatCnDate, formatCnDateTime } from "../lib/dataAsOf";
import { accentAlpha, useThemeTokens } from "../styles/tokens";
import { ReEvalDrawer } from "./research/ReEvalDrawer";
import { RunBacktestDrawer } from "./research/RunBacktestDrawer";
import { PredictionReplayPanel } from "./research/PredictionReplayPanel";

type TabId = "cases" | "factors" | "backtests" | "predictions" | "supply_chain";

const TABS: { id: TabId; label: string }[] = [
  { id: "cases", label: "选股案例" },
  { id: "factors", label: "因子库" },
  { id: "backtests", label: "回测中心" },
  { id: "predictions", label: "预测战绩" },
  { id: "supply_chain", label: "供应链确认" },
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
    <div className="flex h-full w-full flex-col gap-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">研究验证</h1>
          <p className="mt-1 text-[13px] text-muted">
            选股证据链 · 因子 IC/ICIR/分层 · 回测净值 · T+1 预测战绩 · 与风控门禁联动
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
        {tab === "predictions" ? <PredictionsTab onError={setError} /> : null}
        {tab === "supply_chain" ? <SupplyChainPendingTab onError={setError} /> : null}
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
              <span className="text-[11px] text-muted">{formatCnDate(c.created_at)}</span>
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
  const [sub, setSub] = useState<"library" | "mining">("library");
  const [items, setItems] = useState<any[]>([]);
  const [factorTotal, setFactorTotal] = useState(0);
  const [factorPage, setFactorPage] = useState(1);
  const [factorPageSize, setFactorPageSize] = useState(() => readStoredPageSize(20));
  const [selected, setSelected] = useState<any | null>(null);
  const [logs, setLogs] = useState<any[]>([]);
  const [hitStats, setHitStats] = useState<any[]>([]);
  const [overview, setOverview] = useState<any | null>(null);
  const [originFilter, setOriginFilter] = useState<string>("all");
  const [reEvalOpen, setReEvalOpen] = useState(false);
  const [compareWindows, setCompareWindows] = useState<string[]>([]);

  const load = useCallback(async () => {
    const q = new URLSearchParams({
      limit: String(factorPageSize),
      offset: String((factorPage - 1) * factorPageSize),
      sort: "abs_ic",
    });
    if (originFilter && originFilter !== "all") q.set("origin", originFilter);
    const res = await fetch(`/api/factors?${q}`);
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
    setFactorTotal(Number(data.total ?? data.count ?? 0));
  }, [originFilter, factorPage, factorPageSize]);

  const loadOverview = useCallback(async () => {
    const res = await fetch("/api/factors/overview");
    if (!res.ok) throw new Error(await res.text());
    setOverview(await res.json());
  }, []);

  const loadLogs = useCallback(async () => {
    const res = await fetch("/api/factors/mining-logs?limit=100");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setLogs(data.items || []);
  }, []);

  const loadHits = useCallback(async () => {
    const res = await fetch("/api/factors/hit-stats");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setHitStats(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
    void loadOverview().catch(() => undefined);
    void loadHits().catch(() => undefined);
  }, [load, loadOverview, loadHits, onError]);

  useEffect(() => {
    if (sub === "mining") {
      void loadLogs().catch((e: Error) => onError(e.message));
    }
  }, [sub, loadLogs, onError]);

  const openFactor = async (id: string) => {
    const res = await fetch(`/api/factors/${id}`);
    if (!res.ok) throw new Error(await res.text());
    setSelected(await res.json());
  };

  const openFactorFromMining = (factorId: string) => {
    setSub("library");
    void openFactor(factorId).catch((e: Error) => onError(e.message));
  };

  const factorLabel = (f: { display_name?: string; name?: string } | null | undefined) =>
    (f?.display_name || f?.name || "").trim() || "—";

  const statusTone = (f: any): "fresh" | "warn" | "muted" | "up" => {
    const cov = String(f?.eval_coverage || "");
    if (cov === "eval_failed") return "up";
    if (cov === "pending_data") return "warn";
    if (cov === "unevaluated") return "muted";
    const s = String(f?.status || "");
    if (s === "valid") return "fresh";
    if (s === "decayed") return "warn";
    if (s === "failed") return "up";
    return "muted";
  };

  const originTone = (o: string): "fresh" | "warn" | "muted" | "info" => {
    if (o === "auto_mined") return "fresh";
    if (o === "qlib_builtin") return "info";
    return "muted";
  };

  const familyGroups = useMemo(() => {
    const order = ["KBAR", "Price", "Volume", "Rolling"];
    const map: Record<string, any[]> = {};
    for (const f of items) {
      const fam = String(f.family || f.category || "other");
      (map[fam] ||= []).push(f);
    }
    const keys = [
      ...order.filter((k) => map[k]?.length),
      ...Object.keys(map).filter((k) => !order.includes(k)).sort(),
    ];
    return keys.map((k) => {
      const list = map[k] || [];
      return {
        key: k,
        label: list[0]?.family_label || overview?.by_family?.[k] || k,
        items: list,
        valid: list.filter((x) => x.status === "valid").length,
        decayed: list.filter((x) => x.status === "decayed").length,
      };
    });
  }, [items, overview]);

  const splitEvals = useMemo(() => {
    const evs = selected?.evaluations || [];
    const bySplit: Record<string, any> = {};
    for (const e of evs) {
      const split = e?.meta?.split;
      if (split) bySplit[split] = e;
    }
    return bySplit;
  }, [selected]);

  const evalsByWindow = useMemo(() => {
    const evs = selected?.evaluations || [];
    const map: Record<string, any[]> = {};
    for (const e of evs) {
      const key = `${e.start_date}→${e.end_date}`;
      (map[key] ||= []).push(e);
    }
    return Object.entries(map)
      .map(([key, list]) => {
        const primary =
          list.find((x) => x?.meta?.primary || x?.meta?.split === "test") || list[0];
        return { key, list, primary, start: primary?.start_date, end: primary?.end_date };
      })
      .sort((a, b) => String(b.end || "").localeCompare(String(a.end || "")));
  }, [selected]);

  useEffect(() => {
    setCompareWindows([]);
  }, [selected?.id]);

  const latest =
    splitEvals.test ||
    (selected?.evaluations || []).find((e: any) => e?.meta?.primary) ||
    selected?.evaluations?.[0];

  const multiRangeIcOption = useMemo(() => {
    const keys = compareWindows.length
      ? compareWindows
      : evalsByWindow.slice(0, 3).map((w) => w.key);
    const colors = [tokens.accent, tokens.warn || "#c9a227", tokens.down, tokens.text.muted];
    const series = keys.map((key, idx) => {
      const group = evalsByWindow.find((w) => w.key === key);
      const ev =
        group?.list.find((x) => x?.meta?.split === "test" || x?.meta?.primary) || group?.primary;
      const seriesPts = ev?.ic_series || [];
      return {
        name: key,
        type: "line" as const,
        data: seriesPts.map((p: any) => [p.date, p.ic]),
        smooth: true,
        showSymbol: false,
        lineStyle: { color: colors[idx % colors.length], width: 2 },
      };
    });
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      legend: { textStyle: { color: tokens.text.muted, fontSize: 10 }, top: 0 },
      grid: { left: 40, right: 16, top: 40, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series,
    };
  }, [compareWindows, evalsByWindow, tokens, themeId]);

  const splitCurveOption = useMemo(() => {
    const splits = ["train", "valid", "test"] as const;
    const colors = [tokens.text.muted, tokens.warn || "#c9a227", tokens.accent];
    const series = splits.map((name, idx) => {
      const ev = splitEvals[name];
      const seriesPts = ev?.ic_series || [];
      return {
        name: name === "train" ? "训练" : name === "valid" ? "验证" : "测试",
        type: "line" as const,
        data: seriesPts.map((p: any) => [p.date, p.ic]),
        smooth: true,
        showSymbol: false,
        lineStyle: { color: colors[idx], width: name === "test" ? 2.5 : 1.5 },
      };
    });
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      legend: { textStyle: { color: tokens.text.muted, fontSize: 11 }, top: 0 },
      grid: { left: 40, right: 16, top: 36, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        axisLine: { lineStyle: { color: tokens.border.line } },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series,
    };
  }, [splitEvals, tokens, themeId]);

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

  const logStatusLabel = (s: string) =>
    ({ accepted: "通过", rejected: "拒绝", duplicate: "重复", invalid: "非法" } as Record<string, string>)[s] || s;

  return (
    <div className="space-y-3">
      {overview ? (
        <Card className="p-4">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
              <h3 className="text-[13px] font-semibold text-ink">因子库概览</h3>
              <p className="mt-1 text-[12px] text-muted">
                有效 {overview.valid}（builtin {overview.builtin_valid}/{overview.builtin_total} · mined{" "}
                {overview.mined_valid}/{overview.mined_total}）· 合计 {overview.total}
              </p>
              {overview.coverage ? (
                <div className="mt-3 space-y-1.5">
                  <p className="text-[12px] text-ink">
                    评估队列 · 总因子 {overview.coverage.total} · 已评估 {overview.coverage.evaluated} · 待数据{" "}
                    {overview.coverage.pending_data} · 失败 {overview.coverage.failed}
                    {overview.coverage.eta_trading_days != null ? (
                      <>
                        {" "}
                        · 按当前速度预计 {overview.coverage.eta_trading_days} 个交易日全覆盖
                      </>
                    ) : null}
                  </p>
                  <div className="h-1.5 w-full max-w-xl overflow-hidden rounded bg-elevated">
                    <div
                      className="h-full rounded bg-accent/70 transition-all"
                      style={{
                        width: `${
                          overview.coverage.total
                            ? Math.min(
                                100,
                                Math.round(
                                  (Number(overview.coverage.evaluated) / Number(overview.coverage.total)) *
                                    100
                                )
                              )
                            : 0
                        }%`,
                      }}
                    />
                  </div>
                  <p className="text-[11px] text-muted">
                    未评估 {overview.coverage.unevaluated}（灰）· 待数据附原因 · 评估失败可点开重试
                  </p>
                </div>
              ) : null}
            </div>
            <div className="flex flex-wrap gap-2">
              {(overview.top5 || []).map((t: any, i: number) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => void openFactor(t.id).catch((e: Error) => onError(e.message))}
                  className="rounded border border-line px-2 py-1 text-left text-[11px] text-muted hover:border-accent-dim"
                >
                  Top{i + 1} {t.name} · |IC| {(t.abs_ic ?? 0).toFixed?.(4) ?? t.abs_ic}
                </button>
              ))}
            </div>
          </div>
        </Card>
      ) : null}

      <div className="flex flex-wrap items-center gap-2">
        <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1 w-fit">
          {(
            [
              { id: "library" as const, label: "因子库" },
              { id: "mining" as const, label: "挖掘记录" },
            ] as const
          ).map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setSub(t.id)}
              className={[
                "rounded-[6px] px-3 py-1.5 text-[12px] transition-colors",
                sub === t.id ? "bg-elevated text-accent" : "text-muted hover:text-ink",
              ].join(" ")}
            >
              {t.label}
            </button>
          ))}
        </div>
        {sub === "library" ? (
          <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1">
            {(
              [
                { id: "all", label: "全部" },
                { id: "qlib_builtin", label: "qlib内置" },
                { id: "auto_mined,llm_mined,alt_data", label: "自动挖掘" },
                { id: "alt_data", label: "另类数据" },
                { id: "manual", label: "人工" },
              ] as const
            ).map((o) => (
              <button
                key={o.id}
                type="button"
                onClick={() => {
                  setOriginFilter(o.id);
                  setFactorPage(1);
                }}
                className={[
                  "rounded-[6px] px-2.5 py-1 text-[11px]",
                  originFilter === o.id ? "bg-elevated text-accent" : "text-muted hover:text-ink",
                ].join(" ")}
              >
                {o.label}
              </button>
            ))}
          </div>
        ) : null}
      </div>

      {sub === "mining" ? (
        <Card className="p-0">
          <div className="border-b border-line px-4 py-3 text-[13px] font-semibold text-ink">
            每晚挖掘候选 / 通过 / 拒绝清单
          </div>
          <Table>
            <THead>
              <TR>
                <TH>时间</TH>
                <TH>表达式</TH>
                <TH>状态</TH>
                <TH>原因</TH>
                <TH>思路</TH>
                <TH>操作</TH>
              </TR>
            </THead>
            <TBody>
              {logs.length === 0 ? (
                <TR>
                  <TD colSpan={6} className="py-8 text-center text-muted">
                    暂无挖掘记录。等待 22:00 任务或手动触发因子挖掘。
                  </TD>
                </TR>
              ) : (
                logs.map((l) => (
                  <TR key={l.id}>
                    <TD className="font-mono text-[11px] whitespace-nowrap">
                      {formatCnDateTime(l.created_at)}
                    </TD>
                    <TD className="font-mono text-[11px] max-w-[220px] truncate" title={l.expression}>
                      {l.expression}
                    </TD>
                    <TD>
                      <Badge tone={l.status === "accepted" ? "fresh" : l.status === "duplicate" ? "warn" : "muted"}>
                        {logStatusLabel(l.status)}
                      </Badge>
                    </TD>
                    <TD className="text-[11px] text-muted max-w-[240px]">{l.reason || "—"}</TD>
                    <TD className="text-[11px] text-muted max-w-[200px] truncate" title={l.rationale || ""}>
                      {l.rationale || "—"}
                    </TD>
                    <TD>
                      {l.status === "accepted" && l.factor_id ? (
                        <button
                          type="button"
                          className="text-[11px] text-accent hover:underline"
                          onClick={() => openFactorFromMining(String(l.factor_id))}
                        >
                          查看因子
                        </button>
                      ) : (
                        <span className="text-[11px] text-muted">—</span>
                      )}
                    </TD>
                  </TR>
                ))
              )}
            </TBody>
          </Table>
          {hitStats.length > 0 ? (
            <div className="border-t border-line px-4 py-3">
              <h4 className="mb-2 text-[12px] font-semibold text-ink">案例回检 · 因子命中率</h4>
              <div className="flex flex-wrap gap-2">
                {hitStats.map((h) => (
                  <span key={h.factor_id} className="rounded border border-line px-2 py-1 text-[11px] text-muted">
                    {h.factor_name}: {h.hit_rate == null ? "未回检" : `${(h.hit_rate * 100).toFixed(0)}%`}（{h.cases} 案）
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </Card>
      ) : (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] lg:items-start">
          {/* 左列：因子列表 + 分页（同列，避免 Pagination 被 grid 挤到右栏） */}
          <div className="flex min-h-0 flex-col gap-2 lg:sticky lg:top-0 lg:max-h-[calc(100vh-11rem)]">
            <div className="min-h-0 flex-1 space-y-4 overflow-y-auto pr-1">
              {familyGroups.length === 0 ? (
                <p className="py-12 text-center text-[13px] text-muted">
                  暂无因子。可执行 scripts/seed_alpha158.py 导入 Alpha158。
                </p>
              ) : (
                familyGroups.map((g) => (
                  <div key={g.key} className="space-y-2">
                    <div className="flex items-center justify-between px-1">
                      <h4 className="text-[12px] font-semibold text-ink">
                        {g.label}
                        <span className="ml-2 font-normal text-muted">
                          有效 {g.valid} / 衰减 {g.decayed} / {g.items.length}
                        </span>
                      </h4>
                    </div>
                    {g.items.map((f: any) => (
                      <button
                        key={f.id}
                        type="button"
                        onClick={() => void openFactor(f.id).catch((e: Error) => onError(e.message))}
                        className={[
                          "flex w-full items-center justify-between gap-3 rounded-[8px] border px-4 py-3 text-left transition-colors",
                          selected?.id === f.id
                            ? "border-accent-dim bg-elevated"
                            : "border-line bg-panel hover:border-accent-dim",
                        ].join(" ")}
                      >
                        <div>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[14px] text-ink">{factorLabel(f)}</span>
                            {f.display_name && f.display_name !== f.name ? (
                              <span className="font-mono text-[11px] text-muted">{f.name}</span>
                            ) : null}
                            <Badge
                              tone={statusTone(f)}
                              title={f.eval_detail || undefined}
                            >
                              {f.display_status_label || f.status_label || f.status}
                            </Badge>
                            <Badge tone={originTone(f.origin || "manual")}>
                              {f.origin_label || f.origin}
                            </Badge>
                            {f.beats_benchmark ? <Badge tone="fresh">超越基准</Badge> : null}
                          </div>
                          <p className="mt-1 text-[12px] text-muted truncate max-w-[320px]">
                            {f.formula || f.expression || "—"}
                          </p>
                          {f.eval_detail &&
                          (f.eval_coverage === "pending_data" || f.eval_coverage === "eval_failed") ? (
                            <p
                              className={[
                                "mt-1 text-[11px] truncate max-w-[320px]",
                                f.eval_coverage === "eval_failed" ? "text-up" : "text-warn",
                              ].join(" ")}
                            >
                              {f.eval_detail}
                            </p>
                          ) : null}
                        </div>
                        <div className="text-right font-mono text-[12px] text-muted">
                          <div>|IC| {f.latest_abs_ic ?? "—"}</div>
                          <div>ICIR {f.latest_icir ?? "—"}</div>
                        </div>
                      </button>
                    ))}
                  </div>
                ))
              )}
            </div>
            <div className="shrink-0 border-t border-line bg-base pt-1">
              <Pagination
                total={factorTotal}
                page={factorPage}
                pageSize={factorPageSize}
                onPageChange={setFactorPage}
                onPageSizeChange={(n) => {
                  setFactorPageSize(n);
                  setFactorPage(1);
                }}
              />
            </div>
          </div>

          {/* 右列：选中因子详情，独立滚动，与左列同高 */}
          <div className="min-h-0 space-y-4 lg:max-h-[calc(100vh-11rem)] lg:overflow-y-auto pr-1">
            {!selected ? (
              <p className="py-16 text-center text-[13px] text-muted">选择因子查看挖掘理由与三段评估曲线</p>
            ) : (
              <>
                {selected.display_name && selected.display_name !== selected.name ? (
                  <div className="px-1">
                    <span className="text-[14px] font-semibold text-ink">{selected.display_name}</span>
                    <span className="ml-2 font-mono text-[11px] text-muted">{selected.name}</span>
                  </div>
                ) : null}
                {(selected.rationale || selected.description || selected.meta?.description) && (
                  <Card className="p-4">
                    <h3 className="text-[13px] font-semibold text-ink">中文解读</h3>
                    <p className="mt-2 text-[13px] text-muted leading-relaxed">
                      {selected.description || selected.rationale || selected.meta?.description}
                    </p>
                    {selected.formula ? (
                      <p className="mt-3 font-mono text-[11px] text-ink break-all">
                        qlib 表达式：{selected.formula}
                      </p>
                    ) : null}
                    {selected.beats_benchmark ? (
                      <p className="mt-2 text-[12px] text-fresh">
                        {selected.meta?.benchmark_note || "已超越同家族 Alpha158 基准"}
                      </p>
                    ) : null}
                  </Card>
                )}
                {!selected.rationale && !selected.description && !selected.meta?.description && selected.formula ? (
                  <Card className="p-4">
                    <h3 className="text-[13px] font-semibold text-ink">qlib 表达式</h3>
                    <p className="mt-2 font-mono text-[11px] text-ink break-all">{selected.formula}</p>
                  </Card>
                ) : null}
                {selected.eval_coverage === "eval_failed" || selected.eval_coverage === "pending_data" ? (
                  <Card className="p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div>
                        <h3 className="text-[13px] font-semibold text-ink">
                          {selected.eval_coverage === "eval_failed" ? "评估失败" : "待数据"}
                        </h3>
                        <p
                          className={[
                            "mt-1 text-[12px]",
                            selected.eval_coverage === "eval_failed" ? "text-up" : "text-warn",
                          ].join(" ")}
                        >
                          {selected.eval_detail ||
                            (selected.eval_coverage === "eval_failed"
                              ? "评估运行失败"
                              : "依赖数据未就绪")}
                        </p>
                      </div>
                      {selected.eval_coverage === "eval_failed" ? (
                        <Button size="sm" onClick={() => setReEvalOpen(true)}>
                          重试评估
                        </Button>
                      ) : null}
                    </div>
                  </Card>
                ) : null}
                <Card className="p-4">
                  <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-[13px] font-semibold text-ink">
                      {factorLabel(selected)} · 三段 IC 曲线
                    </h3>
                    <Button size="sm" onClick={() => setReEvalOpen(true)}>
                      重新评估
                    </Button>
                  </div>
                  {Object.keys(splitEvals).length >= 2 ? (
                    <ReactECharts option={splitCurveOption} style={{ height: 240 }} opts={{ renderer: "canvas" }} />
                  ) : latest?.ic_series?.length ? (
                    <ReactECharts option={icOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
                  ) : (
                    <p className="py-8 text-center text-[12px] text-muted">无 IC 序列</p>
                  )}
                </Card>
                {evalsByWindow.length >= 2 ? (
                  <Card className="p-4">
                    <h3 className="text-[13px] font-semibold text-ink">多区间 IC 对比</h3>
                    <p className="mb-2 text-[11px] text-muted">勾选下方评估历史中的区间进行对比（默认最近 3 个）</p>
                    <div className="mb-2 flex flex-wrap gap-2">
                      {evalsByWindow.map((w) => {
                        const on = compareWindows.includes(w.key);
                        return (
                          <button
                            key={w.key}
                            type="button"
                            onClick={() =>
                              setCompareWindows((prev) =>
                                on ? prev.filter((k) => k !== w.key) : [...prev, w.key],
                              )
                            }
                            className={[
                              "rounded border px-2 py-1 text-[11px]",
                              on ? "border-accent text-accent bg-elevated" : "border-line text-muted",
                            ].join(" ")}
                          >
                            {w.key} · IC {w.primary?.ic ?? "—"}
                          </button>
                        );
                      })}
                    </div>
                    <ReactECharts option={multiRangeIcOption} style={{ height: 240 }} opts={{ renderer: "canvas" }} />
                  </Card>
                ) : null}
                <Card className="p-4">
                  <h3 className="text-[13px] font-semibold text-ink">分层年化收益（测试段优先）</h3>
                  {latest?.layer_annual?.length ? (
                    <ReactECharts option={layerOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
                  ) : (
                    <p className="py-8 text-center text-[12px] text-muted">无分层数据</p>
                  )}
                </Card>
                <Card className="p-0">
                  <div className="border-b border-line px-4 py-3 text-[13px] font-semibold text-ink">
                    评估历史（按区间分组）
                  </div>
                  {evalsByWindow.length === 0 ? (
                    <p className="py-8 text-center text-[12px] text-muted">暂无评估</p>
                  ) : (
                    evalsByWindow.map((w) => (
                      <div key={w.key} className="border-b border-line last:border-0">
                        <div className="flex items-center justify-between bg-elevated/40 px-4 py-2">
                          <span className="font-mono text-[12px] text-ink">{w.key}</span>
                          <Badge tone="info">IC {w.primary?.ic ?? "—"}</Badge>
                        </div>
                        <Table>
                          <THead>
                            <TR>
                              <TH>分段</TH>
                              <TH>IC</TH>
                              <TH>ICIR</TH>
                              <TH>胜率</TH>
                              <TH>多空夏普</TH>
                            </TR>
                          </THead>
                          <TBody>
                            {w.list.map((e: any) => (
                              <TR key={e.id}>
                                <TD className="text-[11px]">{e.meta?.split || "—"}</TD>
                                <TD>{e.ic}</TD>
                                <TD>{e.icir}</TD>
                                <TD>{e.ic_win_rate}</TD>
                                <TD>{e.long_short_sharpe}</TD>
                              </TR>
                            ))}
                          </TBody>
                        </Table>
                      </div>
                    ))
                  )}
                </Card>
                <ReEvalDrawer
                  open={reEvalOpen}
                  factorId={selected.id}
                  factorName={factorLabel(selected)}
                  onClose={() => setReEvalOpen(false)}
                  onError={onError}
                  onDone={(factor) => setSelected(factor)}
                />
              </>
            )}
          </div>
        </div>
      )}
    </div>
  );
}

function TradesPaged({ trades }: { trades: any[] }) {
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => readStoredPageSize(20));
  const total = trades.length;
  const slice = trades.slice((page - 1) * pageSize, page * pageSize);
  return (
    <>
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
          {slice.map((t: any) => (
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
      <div className="px-3">
        <Pagination
          total={total}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(n) => {
            setPageSize(n);
            setPage(1);
          }}
        />
      </div>
    </>
  );
}

function formatMaxDrawdownPct(v: number | null | undefined, digits = 2): string {
  const n = Math.abs(Number(v ?? 0));
  return `-${(n * 100).toFixed(digits)}%`;
}

function normalizeDrawdown(v: number | null | undefined): number {
  const n = Number(v ?? 0);
  if (!Number.isFinite(n) || n === 0) return 0;
  return -Math.abs(n);
}

function BacktestListItem({
  b,
  selectedId,
  inCompare,
  onSelect,
}: {
  b: any;
  selectedId?: string;
  inCompare?: boolean;
  onSelect: () => void;
}) {
  const expr = b.params?.factor_expression || "—";
  const topk = b.params?.topk ?? "—";
  return (
    <button
      type="button"
      onClick={onSelect}
      className={[
        "flex w-full flex-col gap-1 rounded-[8px] border px-4 py-3 text-left",
        selectedId === b.id ? "border-accent-dim bg-elevated" : "border-line bg-panel hover:border-accent-dim",
        inCompare ? "ring-1 ring-accent/40" : "",
      ].join(" ")}
    >
      <span className="text-[14px] text-ink">{b.name}</span>
      <span className="font-mono text-[11px] text-muted">
        {expr} · topk={topk} · {b.start_date} → {b.end_date}
      </span>
      <div className="mt-1 flex flex-wrap gap-2">
        <Badge tone="accent">年化 {((b.metrics?.annual_return ?? 0) * 100).toFixed(1)}%</Badge>
        <Badge tone="info">夏普 {(b.metrics?.sharpe ?? 0).toFixed?.(2) ?? b.metrics?.sharpe ?? "—"}</Badge>
        <Badge tone="down">回撤 {formatMaxDrawdownPct(b.metrics?.max_drawdown, 1)}</Badge>
      </div>
    </button>
  );
}

function BacktestsTab({ onError }: { onError: (e: string | null) => void }) {
  const { tokens, themeId } = useThemeTokens();
  const [items, setItems] = useState<any[]>([]);
  const [selected, setSelected] = useState<any | null>(null);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [compareIds, setCompareIds] = useState<string[]>([]);
  const [compareDetails, setCompareDetails] = useState<any[]>([]);
  const [accExpanded, setAccExpanded] = useState(false);
  const [cleaningSamples, setCleaningSamples] = useState(false);

  const load = useCallback(async () => {
    const res = await fetch("/api/backtests");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const researchItems = useMemo(
    () => items.filter((b) => b.category !== "engine_acceptance" && b.category !== "sample"),
    [items],
  );
  const accItems = useMemo(() => items.filter((b) => b.category === "engine_acceptance"), [items]);
  const sampleItems = useMemo(() => items.filter((b) => b.category === "sample"), [items]);

  const cleanupSamples = async () => {
    if (!window.confirm("软删除所有「样例 / 非投研」回测条目？数据仍保留于库，列表不再展示。")) return;
    setCleaningSamples(true);
    try {
      const res = await fetch("/api/backtests/cleanup-samples", { method: "POST" });
      if (!res.ok) throw new Error(await res.text());
      await load();
      if (selected && sampleItems.some((s) => s.id === selected.id)) {
        setSelected(null);
      }
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setCleaningSamples(false);
    }
  };

  const openBt = async (id: string) => {
    const res = await fetch(`/api/backtests/${id}`);
    if (!res.ok) throw new Error(await res.text());
    setSelected(await res.json());
  };

  const onRunComplete = async (ids: string[]) => {
    await load();
    if (ids.length === 1) {
      await openBt(ids[0]);
      setCompareIds([]);
      setCompareDetails([]);
      return;
    }
    if (ids.length > 1) {
      setCompareIds(ids);
      const details = await Promise.all(
        ids.map(async (id) => {
          const res = await fetch(`/api/backtests/${id}`);
          if (!res.ok) return null;
          return res.json();
        }),
      );
      setCompareDetails(details.filter(Boolean));
      if (details[0]) setSelected(details[0]);
    }
  };

  const equityOption = useMemo(() => {
    const eq = selected?.equity || [];
    const bench = selected?.benchmark_equity || [];
    const benchByDate = new Map(bench.map((p: any) => [p.date, p.equity]));
    return {
      backgroundColor: "transparent",
      textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
      grid: { left: 44, right: 16, top: 28, bottom: 32 },
      tooltip: { trigger: "axis" },
      legend: {
        data: ["策略净值", "沪深300", "回撤"],
        textStyle: { color: tokens.text.muted },
        top: 0,
      },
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
          name: "策略净值",
          type: "line",
          data: eq.map((p: any) => p.equity),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tokens.accent, width: 2 },
        },
        {
          name: "沪深300",
          type: "line",
          data: eq.map((p: any) => benchByDate.get(p.date) ?? null),
          smooth: true,
          showSymbol: false,
          lineStyle: { color: tokens.text.muted, width: 1.5, type: "dashed" },
        },
        {
          name: "回撤",
          type: "line",
          yAxisIndex: 1,
          data: eq.map((p: any) => normalizeDrawdown(p.drawdown)),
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
        <p className="text-[13px] text-muted">
          真实 Qlib TopkDropout；列表展示因子/区间/topk；区间在发起时指定，立即生效无需重启。
        </p>
        <Button size="sm" onClick={() => setDrawerOpen(true)}>
          发起回测
        </Button>
      </div>

      {compareDetails.length > 1 ? (
        <Card className="p-4">
          <h3 className="mb-2 text-[13px] font-semibold text-ink">并排对比</h3>
          <div className="grid gap-2 md:grid-cols-2 xl:grid-cols-3">
            {compareDetails.map((b) => (
              <button
                key={b.id}
                type="button"
                onClick={() => setSelected(b)}
                className={[
                  "rounded border px-3 py-2 text-left",
                  selected?.id === b.id ? "border-accent bg-elevated" : "border-line",
                ].join(" ")}
              >
                <div className="truncate text-[13px] text-ink">{b.name}</div>
                <div className="font-mono text-[11px] text-muted">
                  {b.start_date}→{b.end_date}
                </div>
                <div className="mt-1 flex flex-wrap gap-1">
                  <Badge tone="accent">年化 {((b.metrics?.annual_return ?? 0) * 100).toFixed(1)}%</Badge>
                  <Badge tone="info">夏普 {(b.metrics?.sharpe ?? 0).toFixed?.(2) ?? "—"}</Badge>
                </div>
              </button>
            ))}
          </div>
        </Card>
      ) : null}

      <div className="grid gap-4 lg:grid-cols-[1fr_1.4fr]">
        <div className="space-y-2">
          {researchItems.map((b) => (
            <BacktestListItem
              key={b.id}
              b={b}
              selectedId={selected?.id}
              inCompare={compareIds.includes(b.id)}
              onSelect={() => void openBt(b.id).catch((e: Error) => onError(e.message))}
            />
          ))}
          {researchItems.length === 0 && accItems.length === 0 && sampleItems.length === 0 ? (
            <p className="py-10 text-center text-[13px] text-muted">暂无回测，点击右上角发起。</p>
          ) : null}
          {researchItems.length === 0 && (accItems.length > 0 || sampleItems.length > 0) ? (
            <p className="py-4 text-center text-[13px] text-muted">暂无投研回测；下方为验收 / 样例分区。</p>
          ) : null}

          {sampleItems.length > 0 ? (
            <Card className="border-warn/30 p-3">
              <div className="mb-2 flex items-center justify-between gap-2">
                <div>
                  <h4 className="text-[13px] font-semibold text-ink">样例 / 非投研产出</h4>
                  <p className="text-[11px] text-muted">{sampleItems.length} 条 · 可一键软删除</p>
                </div>
                <Button size="sm" variant="secondary" disabled={cleaningSamples} onClick={() => void cleanupSamples()}>
                  {cleaningSamples ? "清理中…" : "清理样例"}
                </Button>
              </div>
              <div className="space-y-2">
                {sampleItems.map((b) => (
                  <BacktestListItem
                    key={b.id}
                    b={b}
                    selectedId={selected?.id}
                    onSelect={() => void openBt(b.id).catch((e: Error) => onError(e.message))}
                  />
                ))}
              </div>
            </Card>
          ) : null}

          {accItems.length > 0 ? (
            <Card className="p-3">
              <button
                type="button"
                className="flex w-full items-center justify-between gap-2 text-left"
                onClick={() => setAccExpanded((v) => !v)}
              >
                <div>
                  <h4 className="text-[13px] font-semibold text-ink">引擎验收（acc-*）</h4>
                  <p className="text-[11px] text-muted">
                    {accItems.length} 条 · qlib_backtest_acceptance 夹具 · 默认折叠
                  </p>
                </div>
                <Badge tone="muted">{accExpanded ? "收起" : "展开"}</Badge>
              </button>
              {accExpanded ? (
                <div className="mt-2 space-y-2">
                  {accItems.map((b) => (
                    <BacktestListItem
                      key={b.id}
                      b={b}
                      selectedId={selected?.id}
                      onSelect={() => void openBt(b.id).catch((e: Error) => onError(e.message))}
                    />
                  ))}
                </div>
              ) : null}
            </Card>
          ) : null}
        </div>

        <div className="space-y-4">
          {!selected ? (
            <p className="py-16 text-center text-[13px] text-muted">选择回测查看详情</p>
          ) : (
            <>
              <Card className="p-4">
                <h3 className="text-[13px] font-semibold text-ink">净值曲线 · 沪深300 · 回撤</h3>
                <p className="mb-1 text-[11px] text-muted">
                  费用假设：
                  {selected.cost_assumptions?.label_zh ||
                    "佣金万2.5（最低5元）+ 印花税0.05%（卖出）"}
                </p>
                <ReactECharts option={equityOption} style={{ height: 260 }} opts={{ renderer: "canvas" }} />
              </Card>
              <Card className="p-4">
                <h3 className="mb-2 text-[13px] font-semibold text-ink">指标</h3>
                <div className="grid grid-cols-3 gap-2 text-[12px]">
                  {[
                    ["年化", `${((selected.metrics?.annual_return ?? 0) * 100).toFixed(2)}%`],
                    [
                      "超额年化",
                      selected.metrics?.excess_annual_return != null
                        ? `${(selected.metrics.excess_annual_return * 100).toFixed(2)}%`
                        : "—",
                    ],
                    ["夏普", selected.metrics?.sharpe != null ? Number(selected.metrics.sharpe).toFixed(2) : "—"],
                    ["最大回撤", formatMaxDrawdownPct(selected.metrics?.max_drawdown)],
                    [
                      "波动率",
                      selected.metrics?.volatility != null
                        ? `${(selected.metrics.volatility * 100).toFixed(2)}%`
                        : "—",
                    ],
                    ["换手", selected.metrics?.turnover != null ? Number(selected.metrics.turnover).toFixed(3) : "—"],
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
                <TradesPaged trades={selected.trades || []} />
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
      <RunBacktestDrawer
        open={drawerOpen}
        onClose={() => setDrawerOpen(false)}
        onError={onError}
        onComplete={(ids) => void onRunComplete(ids)}
        initialExpression={selected?.expression || selected?.factors?.[0]?.formula || undefined}
        initialName={selected?.name}
      />
    </div>
  );
}

function formatRetPct(v: number | null | undefined): string | null {
  if (v == null || Number.isNaN(Number(v))) return null;
  const n = Number(v) * 100;
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function PredictionsTab({ onError }: { onError: (e: string | null) => void }) {
  const { tokens } = useThemeTokens();
  const [subTab, setSubTab] = useState<"daily" | "stats" | "replay">("daily");
  const [stats, setStats] = useState<any | null>(null);
  const [latest, setLatest] = useState<any | null>(null);
  const [running, setRunning] = useState(false);
  const [sideFilter, setSideFilter] = useState<"all" | "long" | "short">("all");
  const [listPage, setListPage] = useState(1);
  const [listPageSize, setListPageSize] = useState(() => readStoredPageSize(20));
  const [predDates, setPredDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [dailyBoard, setDailyBoard] = useState<any | null>(null);

  const loadDaily = useCallback(
    (day: string) => {
      const qs = new URLSearchParams({ date: day });
      if (sideFilter !== "all") qs.set("side", sideFilter);
      return fetch(`/api/predictions/daily?${qs}`)
        .then(async (r) => {
          if (!r.ok) throw new Error(await r.text());
          return r.json();
        })
        .then((data) => setDailyBoard(data));
    },
    [sideFilter],
  );

  const loadDates = useCallback(() => {
    return fetch("/api/predictions/dates?limit=90")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        return r.json();
      })
      .then((data) => {
        const dates: string[] = data.dates || [];
        setPredDates(dates);
        setSelectedDate((prev) => {
          if (prev && dates.includes(prev)) return prev;
          return dates[0] || null;
        });
      });
  }, []);

  const load = useCallback(() => {
    const qs = new URLSearchParams({
      page: String(listPage),
      page_size: String(listPageSize),
    });
    if (sideFilter !== "all") qs.set("side", sideFilter);
    return Promise.all([
      fetch("/api/predictions/stats?days=30").then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
      fetch(`/api/predictions/latest?${qs}`).then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
    ]).then(([s, l]) => {
      setStats(s);
      setLatest(l);
    });
  }, [listPage, listPageSize, sideFilter]);

  useEffect(() => {
    void loadDates().catch((e: Error) => onError(e.message));
  }, [loadDates, onError]);

  useEffect(() => {
    if (subTab !== "daily" || !selectedDate) return;
    void loadDaily(selectedDate).catch((e: Error) => onError(e.message));
  }, [subTab, selectedDate, loadDaily, onError]);

  useEffect(() => {
    if (subTab !== "stats") return;
    void load().catch((e: Error) => onError(e.message));
  }, [subTab, load, onError]);

  const dateIdx = selectedDate ? predDates.indexOf(selectedDate) : -1;
  const goPrevDate = () => {
    if (dateIdx >= 0 && dateIdx < predDates.length - 1) {
      setSelectedDate(predDates[dateIdx + 1]);
    }
  };
  const goNextDate = () => {
    if (dateIdx > 0) {
      setSelectedDate(predDates[dateIdx - 1]);
    }
  };

  const dailyItems = dailyBoard?.items || [];

  const hitOption = useMemo(() => {
    const curve = stats?.hit_curve || [];
    return {
      backgroundColor: "transparent",
      grid: { left: 40, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: curve.map((d: any) => d.date),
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
          name: "命中率",
          type: "line",
          smooth: true,
          data: curve.map((d: any) => d.hit_rate),
          itemStyle: { color: tokens.accent },
          areaStyle: { color: accentAlpha(tokens, 0.12) },
        },
      ],
    };
  }, [stats, tokens]);

  const icOption = useMemo(() => {
    const bars = stats?.ic_bars || [];
    return {
      backgroundColor: "transparent",
      grid: { left: 40, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: bars.map((d: any) => d.date),
        axisLabel: { color: tokens.text.muted, fontSize: 10 },
      },
      yAxis: {
        type: "value",
        axisLabel: { color: tokens.text.muted },
        splitLine: { lineStyle: { color: tokens.border.line } },
      },
      series: [
        {
          name: "预测IC",
          type: "bar",
          data: (bars as any[]).map((d) => ({
            value: d.prediction_ic,
            itemStyle: {
              color: (d.prediction_ic ?? 0) >= 0 ? tokens.up : tokens.down,
            },
          })),
        },
      ],
    };
  }, [stats, tokens]);

  const excessOption = useMemo(() => {
    const curve = stats?.excess_curve || [];
    return {
      backgroundColor: "transparent",
      grid: { left: 48, right: 16, top: 24, bottom: 28 },
      tooltip: { trigger: "axis" },
      xAxis: {
        type: "category",
        data: curve.map((d: any) => d.date),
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
          name: "累计超额",
          type: "line",
          smooth: true,
          data: curve.map((d: any) => d.cum_excess),
          itemStyle: { color: tokens.accent },
        },
      ],
    };
  }, [stats, tokens]);

  const runNow = async () => {
    setRunning(true);
    try {
      const res = await fetch("/api/predictions/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const raw = await res.text();
      let data: { skipped?: boolean; reason?: string; detail?: string; ok?: boolean } = {};
      try {
        data = raw ? (JSON.parse(raw) as typeof data) : {};
      } catch {
        throw new Error(raw.slice(0, 240) || `HTTP ${res.status}`);
      }
      if (!res.ok) {
        const detail = data.detail;
        throw new Error(
          typeof detail === "string" ? detail : raw.slice(0, 240) || `HTTP ${res.status}`,
        );
      }
      if (data.skipped) {
        onError(data.reason || "预测已跳过");
      } else {
        onError(null);
      }
      await loadDates();
      if (subTab === "stats") {
        await load();
      } else if (selectedDate) {
        await loadDaily(selectedDate);
      }
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setRunning(false);
    }
  };

  const items = latest?.items || [];
  const diag = stats?.diag;
  const chartsEmpty =
    !(stats?.hit_curve?.length > 0) &&
    !(stats?.excess_curve?.length > 0) &&
    !(stats?.ic_bars || []).some((d: any) => d.prediction_ic != null);
  const diagMessage =
    typeof diag?.message === "string" && diag.message.trim() ? diag.message : null;
  const showScoreboardEmpty = chartsEmpty && (diagMessage || (diag?.judged ?? 0) === 0);

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1 w-fit">
        {(
          [
            { id: "daily" as const, label: "每日回看" },
            { id: "stats" as const, label: "统计看板" },
            { id: "replay" as const, label: "预测回放" },
          ] as const
        ).map((t) => (
          <button
            key={t.id}
            type="button"
            onClick={() => setSubTab(t.id)}
            className={[
              "rounded-[6px] px-3 py-1.5 text-[12px] transition-colors duration-150",
              subTab === t.id ? "bg-elevated text-accent" : "text-muted hover:text-ink",
            ].join(" ")}
          >
            {t.label}
          </button>
        ))}
      </div>

      {subTab === "replay" ? <PredictionReplayPanel onError={onError} /> : null}

      {subTab === "daily" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <div>
              <h2 className="text-[15px] font-semibold text-ink">每日回看</h2>
              <p className="mt-1 text-[12px] text-muted">
                按预测日查看历史清单 · 现价/支撑/因子贡献为预测当时快照 ·{" "}
                {dailyBoard?.snapshot_hint || "快照字段自上线日起积累"}
              </p>
            </div>
            <Button variant="secondary" size="sm" disabled={running} onClick={() => void runNow()}>
              {running ? "生成中…" : "立即生成 T+1"}
            </Button>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            <Button variant="secondary" size="sm" disabled={dateIdx < 0 || dateIdx >= predDates.length - 1} onClick={goPrevDate}>
              ← 更早
            </Button>
            <select
              className="rounded border border-line bg-panel px-2 py-1 text-[13px] text-ink"
              value={selectedDate || ""}
              onChange={(e) => setSelectedDate(e.target.value || null)}
            >
              {predDates.length === 0 ? <option value="">无预测日期</option> : null}
              {predDates.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>
            <Button variant="secondary" size="sm" disabled={dateIdx <= 0} onClick={goNextDate}>
              更晚 →
            </Button>
            <div className="flex overflow-hidden rounded-[6px] border border-line text-[11px]">
              {(
                [
                  { id: "all" as const, label: "全部" },
                  { id: "long" as const, label: "看多" },
                  { id: "short" as const, label: "看空" },
                ] as const
              ).map((s) => (
                <button
                  key={s.id}
                  type="button"
                  className={[
                    "px-2 py-0.5",
                    sideFilter === s.id ? "bg-elevated text-accent" : "text-muted",
                  ].join(" ")}
                  onClick={() => setSideFilter(s.id)}
                >
                  {s.label}
                </button>
              ))}
            </div>
          </div>

          <Card>
            <div className="border-b border-line px-4 py-2 text-[12px] text-muted">
              预测日 {selectedDate || "—"} · 目标日 {dailyBoard?.target_date || "—"} · {dailyItems.length} 只
            </div>
            {dailyItems.length === 0 ? (
              <p className="px-4 py-8 text-center text-[13px] text-muted">当日无预测</p>
            ) : (
              <div className="overflow-x-auto">
                <Table>
                  <THead>
                    <TR>
                      <TH>方向</TH>
                      <TH>代码</TH>
                      <TH>名称</TH>
                      <TH className="text-right">现价</TH>
                      <TH className="text-right">5日支撑</TH>
                      <TH className="text-right">分数</TH>
                      <TH>贡献因子 Top3</TH>
                      <TH>回检</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {dailyItems.map((it: any) => {
                      const factors = (it.top_factors || it.contributions || []).slice(0, 3);
                      const ret1 = formatRetPct(it.ret_t1);
                      const ret5 = formatRetPct(it.ret_t5);
                      return (
                        <TR key={it.id}>
                          <TD>
                            <Badge tone={it.direction === "long" || it.side === "long" ? "up" : "down"}>
                              {it.view || (it.direction === "short" ? "看空" : "看多")}
                            </Badge>
                          </TD>
                          <TD className="font-num">
                            <Link className="text-accent hover:underline" to={`/stock/${encodeURIComponent(it.symbol)}`}>
                              {it.symbol}
                            </Link>
                          </TD>
                          <TD className="text-[13px]">{it.name || "—"}</TD>
                          <TD className="text-right font-num">
                            {it.price_at_predict == null ? "—" : Number(it.price_at_predict).toFixed(2)}
                          </TD>
                          <TD className="text-right font-num">
                            {it.support_5d == null ? "—" : Number(it.support_5d).toFixed(2)}
                          </TD>
                          <TD className="text-right font-num">
                            {it.score == null ? "—" : Number(it.score).toFixed(3)}
                          </TD>
                          <TD className="text-[11px] text-muted">
                            {factors.length === 0
                              ? "—"
                              : factors.map((c: any, i: number) => (
                                  <span
                                    key={`${c.name}-${i}`}
                                    title={c.value != null ? `因子值 ${Number(c.value).toFixed(4)}` : undefined}
                                    className="mr-2 inline-block"
                                  >
                                    {c.name}({Number(c.contribution ?? c.contrib ?? 0).toFixed(2)})
                                  </span>
                                ))}
                          </TD>
                          <TD className="text-[11px]">
                            <div className="space-y-0.5">
                              <div>
                                T+1{" "}
                                {ret1 == null ? (
                                  <span className="text-muted">待回检</span>
                                ) : (
                                  <span className={Number(it.ret_t1) >= 0 ? "text-up" : "text-down"}>
                                    {ret1}
                                    {it.hit_t1 === true ? " ✓" : it.hit_t1 === false ? " ✗" : ""}
                                  </span>
                                )}
                              </div>
                              <div>
                                T+5{" "}
                                {ret5 == null ? (
                                  <span className="text-muted">待回检</span>
                                ) : (
                                  <span className={Number(it.ret_t5) >= 0 ? "text-up" : "text-down"}>
                                    {ret5}
                                    {it.hit_t5 === true ? " ✓" : it.hit_t5 === false ? " ✗" : ""}
                                  </span>
                                )}
                              </div>
                            </div>
                          </TD>
                        </TR>
                      );
                    })}
                  </TBody>
                </Table>
              </div>
            )}
          </Card>
        </div>
      ) : null}

      {subTab === "stats" ? (
    <div className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h2 className="text-[15px] font-semibold text-ink">预测战绩</h2>
          <p className="mt-1 text-[12px] text-muted">
            近30日方向命中率 · 每日预测IC（Spearman）· Top20 vs 沪深300 累计超额 · 模型预测仅供参考
          </p>
        </div>
        <Button variant="secondary" size="sm" disabled={running} onClick={() => void runNow()}>
          {running ? "生成中…" : "立即生成 T+1"}
        </Button>
      </div>

      {showScoreboardEmpty ? (
        <div className="rounded-[8px] border border-line bg-panel px-4 py-4 text-[13px] text-muted">
          <p className="text-ink">{diagMessage || "战绩暂无数据点，请先补齐收盘数据并运行卡片回检。"}</p>
          {diag ? (
            <p className="mt-2 font-num text-[11px]">
              pred_cards={diag.pred_cards ?? 0} · judged={diag.judged ?? 0} · no_price=
              {diag.no_price ?? 0} · unreviewed={diag.unreviewed ?? 0}
              {diag.bench_missing ? " · bench_missing" : ""}
            </p>
          ) : null}
        </div>
      ) : null}

      <div className="grid gap-3 sm:grid-cols-3">
        <article className="rounded-[8px] border border-line bg-panel px-4 py-3">
          <p className="text-[11px] text-muted">近窗命中率</p>
          <p className="font-num mt-1 text-[24px] text-ink">
            {stats?.overall_hit_rate == null
              ? "—"
              : `${(stats.overall_hit_rate * 100).toFixed(0)}%`}
          </p>
          <p className="text-[11px] text-muted">
            {stats?.overall_hits ?? 0}/{stats?.overall_reviewed ?? 0} 可判定
          </p>
        </article>
        <article className="rounded-[8px] border border-line bg-panel px-4 py-3">
          <p className="text-[11px] text-muted">历史平均 |ICIR|</p>
          <p className="font-num mt-1 text-[24px] text-ink">
            {stats?.mean_abs_icir == null ? "—" : Number(stats.mean_abs_icir).toFixed(3)}
          </p>
          <p className="text-[11px] text-muted">复合权重来源</p>
        </article>
        <article className="rounded-[8px] border border-line bg-panel px-4 py-3">
          <p className="text-[11px] text-muted">最新预测日</p>
          <p className="font-num mt-1 text-[20px] text-ink">{latest?.prediction_date || "—"}</p>
          <p className="text-[11px] text-muted">目标日 {latest?.target_date || "—"} · {latest?.count || 0} 只</p>
        </article>
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <Card>
          <div className="border-b border-line px-4 py-2 text-[12px] text-muted">命中率曲线</div>
          {(stats?.hit_curve?.length ?? 0) === 0 && showScoreboardEmpty ? (
            <p className="px-4 py-10 text-center text-[12px] text-muted">无命中率数据点</p>
          ) : (
            <ReactECharts option={hitOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
          )}
        </Card>
        <Card>
          <div className="border-b border-line px-4 py-2 text-[12px] text-muted">每日预测 IC</div>
          {!(stats?.ic_bars || []).some((d: any) => d.prediction_ic != null) && showScoreboardEmpty ? (
            <p className="px-4 py-10 text-center text-[12px] text-muted">无预测 IC 数据点</p>
          ) : (
            <ReactECharts option={icOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
          )}
        </Card>
        <Card>
          <div className="border-b border-line px-4 py-2 text-[12px] text-muted">累计超额（Top20−沪深300）</div>
          {(stats?.excess_curve?.length ?? 0) === 0 ? (
            <p className="px-4 py-10 text-center text-[12px] text-muted">
              {diag?.bench_missing
                ? "沪深300 基准日线不足，超额曲线暂不可用"
                : showScoreboardEmpty
                  ? "无超额数据点"
                  : "暂无超额数据点"}
            </p>
          ) : (
            <ReactECharts option={excessOption} style={{ height: 220 }} opts={{ renderer: "canvas" }} />
          )}
        </Card>
      </div>

      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2 text-[12px] text-muted">
          <span>明日预测清单 · {latest?.disclaimer || "模型预测仅供参考"}</span>
          <div className="flex overflow-hidden rounded-[6px] border border-line text-[11px]">
            {(
              [
                { id: "all" as const, label: "全部" },
                { id: "long" as const, label: "看多" },
                { id: "short" as const, label: "看空" },
              ] as const
            ).map((s) => (
              <button
                key={s.id}
                type="button"
                className={[
                  "px-2 py-0.5",
                  sideFilter === s.id ? "bg-elevated text-accent" : "text-muted",
                ].join(" ")}
                onClick={() => {
                  setSideFilter(s.id);
                  setListPage(1);
                }}
              >
                {s.label}
              </button>
            ))}
          </div>
        </div>
        {items.length === 0 ? (
          <p className="px-4 py-8 text-center text-[13px] text-muted">
            暂无预测。等待 19:00「T+1 预测」任务，或点「立即生成」。
          </p>
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <THead>
                <TR>
                  <TH>方向</TH>
                  <TH>代码</TH>
                  <TH>名称</TH>
                  <TH className="text-right">现价</TH>
                  <TH className="text-right">5日支撑</TH>
                  <TH className="text-right">分数</TH>
                  <TH>贡献因子 Top3</TH>
                  <TH>回检</TH>
                </TR>
              </THead>
              <TBody>
                {items.map((it: any) => (
                  <TR key={it.id}>
                    <TD>
                      <Badge tone={it.side === "long" ? "up" : "down"}>
                        {it.view || (it.side === "short" ? "看空" : it.side === "long" ? "看多" : it.side)}
                      </Badge>
                    </TD>
                    <TD className="font-num">
                      <Link
                        className="text-accent hover:underline"
                        to={`/stock/${encodeURIComponent(it.symbol)}`}
                      >
                        {it.symbol}
                      </Link>
                    </TD>
                    <TD className="text-[13px]">
                      <Link
                        className="text-ink hover:text-accent hover:underline"
                        to={`/stock/${encodeURIComponent(it.symbol)}`}
                      >
                        {it.name || "—"}
                      </Link>
                    </TD>
                    <TD className="text-right font-num">
                      {it.price_at_predict != null
                        ? Number(it.price_at_predict).toFixed(2)
                        : it.last == null
                          ? "—"
                          : Number(it.last).toFixed(2)}
                    </TD>
                    <TD className="text-right font-num">
                      {it.support_5d != null
                        ? Number(it.support_5d).toFixed(2)
                        : it.support_ma5 == null
                          ? "—"
                          : Number(it.support_ma5).toFixed(2)}
                    </TD>
                    <TD className="text-right font-num">
                      {it.score == null ? "—" : Number(it.score).toFixed(3)}
                    </TD>
                    <TD className="text-[12px] text-muted">
                      {(it.contributions || [])
                        .slice(0, 3)
                        .map((c: any) => `${c.name}(${Number(c.contrib).toFixed(2)})`)
                        .join(" · ") || "—"}
                    </TD>
                    <TD>
                      {it.hit === true ? (
                        <Badge tone="up">命中</Badge>
                      ) : it.hit === false ? (
                        <Badge tone="down">未中</Badge>
                      ) : it.verdict === "no_price" ? (
                        <Badge
                          tone="muted"
                          title={`stock_daily 缺 ${it.target_date || it.review_date || "目标日"} 收盘价，补齐后下轮回检自动重试`}
                        >
                          缺价未判定
                        </Badge>
                      ) : (
                        <span className="text-[11px] text-muted">待回检</span>
                      )}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )}
        <div className="border-t border-line px-3">
          <Pagination
            total={Number(latest?.total ?? items.length)}
            page={listPage}
            pageSize={listPageSize}
            onPageChange={setListPage}
            onPageSizeChange={(n) => {
              setListPageSize(n);
              setListPage(1);
            }}
          />
        </div>
      </Card>
    </div>
      ) : null}
    </div>
  );
}

type SupplyChainEvidence = {
  fact_id: string;
  evidence_text: string;
  source?: string;
  period?: string | null;
};

type SupplyChainPendingGroup = {
  group_id: string;
  symbol: string;
  name?: string | null;
  direction: string;
  counterparty: string;
  counterparty_symbol?: string | null;
  relation_type?: string;
  share_of_counterparty?: string | null;
  share_of_revenue?: string | null;
  business_desc?: string | null;
  period?: string | null;
  quality?: string;
  quality_label?: string;
  fact_ids: string[];
  evidences: SupplyChainEvidence[];
};

function SupplyChainPendingTab({ onError }: { onError: (e: string | null) => void }) {
  const [groups, setGroups] = useState<SupplyChainPendingGroup[]>([]);
  const [metaNote, setMetaNote] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [busyKey, setBusyKey] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const res = await fetch("/api/supply-chain/pending?limit=100");
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setGroups(Array.isArray(data.groups) ? data.groups : []);
      setMetaNote(typeof data.meta?.note === "string" ? data.meta.note : null);
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [onError]);

  useEffect(() => {
    void load();
  }, [load]);

  const setGroupStatus = async (g: SupplyChainPendingGroup, status: "confirmed" | "rejected") => {
    setBusyKey(g.group_id);
    try {
      const res = await fetch("/api/supply-chain/pending/group-status", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ fact_ids: g.fact_ids, status }),
      });
      if (!res.ok) throw new Error(await res.text());
      setGroups((prev) => prev.filter((x) => x.group_id !== g.group_id));
      onError(null);
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusyKey(null);
    }
  };

  return (
    <div className="space-y-3">
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line px-4 py-2">
          <div>
            <p className="text-[13px] font-medium text-ink">供应链待确认</p>
            <p className="text-[11px] text-muted">
              按供货/采购对方聚合 · 多条原文为佐证 · 确认一次写入 Neo4j
            </p>
          </div>
          <Button variant="secondary" onClick={() => void load()} disabled={loading}>
            {loading ? "加载中…" : "刷新"}
          </Button>
        </div>
        {metaNote ? (
          <p className="border-b border-line px-4 py-2 text-[11px] leading-relaxed text-muted">
            {metaNote}
          </p>
        ) : null}
        {groups.length === 0 ? (
          <p className="px-4 py-8 text-center text-[12px] text-muted">
            {loading ? "加载中…" : "暂无待确认关系（研报估算才会进队列）"}
          </p>
        ) : (
          <ul className="divide-y divide-line">
            {groups.map((g) => (
              <li key={g.group_id} className="px-4 py-3">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <Link
                        className="inline-flex items-baseline gap-1.5 text-[13px] text-accent hover:underline"
                        to={`/stock/${g.symbol}`}
                      >
                        <span className="font-num">{g.symbol}</span>
                        {g.name ? <span className="text-ink">{g.name}</span> : null}
                      </Link>
                      <Badge tone="warn">{g.quality_label || g.quality || "研报估算"}</Badge>
                      <span className="text-[12px] text-ink">
                        {g.direction === "consume" ? "采购自" : "供应给"}{" "}
                        <span className="font-medium">{g.counterparty}</span>
                        {g.counterparty_symbol ? (
                          <span className="ml-1 font-num text-muted">{g.counterparty_symbol}</span>
                        ) : null}
                      </span>
                      <span className="text-[11px] text-muted">{g.relation_type || ""}</span>
                      <Badge tone="muted">{g.evidences?.length || 0} 条佐证</Badge>
                    </div>
                    <p className="mt-1 text-[11px] text-muted">
                      占对方 {g.share_of_counterparty || "—"} · 占营收 {g.share_of_revenue || "—"}
                      {g.business_desc ? ` · ${g.business_desc}` : ""}
                    </p>
                    <div className="mt-2 space-y-2">
                      <p className="text-[10px] text-muted">佐证原文</p>
                      {(g.evidences || []).map((ev, idx) => (
                        <div
                          key={`${ev.fact_id}-${idx}`}
                          className="rounded border border-line bg-base px-3 py-2"
                        >
                          <p className="whitespace-pre-wrap text-[12px] text-ink">
                            {ev.evidence_text || "—"}
                          </p>
                          {ev.source ? (
                            <p className="mt-1 break-all text-[10px] text-muted">
                              来源：{ev.source}
                              {ev.period ? ` · ${ev.period}` : ""}
                            </p>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <Button
                      disabled={busyKey === g.group_id}
                      onClick={() => void setGroupStatus(g, "confirmed")}
                    >
                      确认关系
                    </Button>
                    <Button
                      variant="secondary"
                      disabled={busyKey === g.group_id}
                      onClick={() => void setGroupStatus(g, "rejected")}
                    >
                      驳回
                    </Button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}
