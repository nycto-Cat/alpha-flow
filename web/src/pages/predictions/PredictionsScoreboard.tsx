/**
 * Live forward prediction scoreboard (daily review + stats).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import { Badge, Button, Card, Table, TBody, TD, TH, THead, TR } from "../../components/ui";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { accentAlpha, useThemeTokens } from "../../styles/tokens";
import { formatFactorTop3, formatRetPct, formatScore } from "./formatters";
import { PredictionRowActions, PredictionToast } from "./PredictionRowActions";

type NextSessionPreview = {
  score_day?: string;
  target_date?: string;
  data_ready?: boolean;
  reason?: string | null;
  coverage_last?: string | null;
};

type PredictionRunStatus = {
  running?: boolean;
  trigger?: string | null;
  last_ok?: boolean | null;
  last_message?: string | null;
  finished_at?: string | null;
};

const RUN_POLL_MS = 3000;

function PredictionRunControls({
  running,
  runTrigger,
  onRun,
  nextSession,
  loadingSession,
}: {
  running: boolean;
  runTrigger?: string | null;
  onRun: () => void;
  nextSession: NextSessionPreview | null;
  loadingSession: boolean;
}) {
  const ready = nextSession?.data_ready === true;
  const scoreDay = nextSession?.score_day;
  const targetDate = nextSession?.target_date;
  const disabled = running || loadingSession || !ready;
  const runningLabel =
    runTrigger === "scheduler" ? "生成中…（定时任务）" : "生成中…";

  return (
    <div className="flex flex-col items-end gap-1">
      {loadingSession ? (
        <p className="text-[11px] text-muted">加载预测会话…</p>
      ) : scoreDay && targetDate ? (
        ready ? (
          <p className="text-[11px] text-muted">
            将生成 <span className="font-mono text-ink">{scoreDay}</span>
            {" → "}
            <span className="font-mono text-ink">{targetDate}</span> 的预测
          </p>
        ) : (
          <p className="max-w-xs text-right text-[11px] text-warn" title={nextSession?.reason || undefined}>
            {nextSession?.reason || "数据未就绪，暂不可生成"}
          </p>
        )
      ) : null}
      <Button variant="secondary" size="sm" disabled={disabled} onClick={onRun}>
        {running ? runningLabel : "立即生成 T+1"}
      </Button>
    </div>
  );
}

export function PredictionsScoreboard({ onError }: { onError: (e: string | null) => void }) {
  const { tokens } = useThemeTokens();
  const [subTab, setSubTab] = useState<"daily" | "stats">("daily");
  const [stats, setStats] = useState<any | null>(null);
  const [latest, setLatest] = useState<any | null>(null);
  const [running, setRunning] = useState(false);
  const [runTrigger, setRunTrigger] = useState<string | null>(null);
  const pollTimerRef = useRef<number | null>(null);
  const pollToastPendingRef = useRef(false);
  const [sideFilter, setSideFilter] = useState<"all" | "long" | "short">("all");
  const [listPage, setListPage] = useState(1);
  const [listPageSize, setListPageSize] = useState(() => readStoredPageSize(20));
  const [predDates, setPredDates] = useState<string[]>([]);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [dailyBoard, setDailyBoard] = useState<any | null>(null);
  const [toast, setToast] = useState<{ message: string; tone: "ok" | "err" } | null>(null);
  const [nextSession, setNextSession] = useState<NextSessionPreview | null>(null);
  const [loadingSession, setLoadingSession] = useState(true);

  const loadNextSession = useCallback(() => {
    setLoadingSession(true);
    return fetch("/api/predictions/next-session")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        return r.json() as Promise<NextSessionPreview>;
      })
      .then((data) => setNextSession(data))
      .finally(() => setLoadingSession(false));
  }, []);

  useEffect(() => {
    void loadNextSession().catch((e: Error) => onError(e.message));
  }, [loadNextSession, onError]);

  const showToast = useCallback((message: string, tone: "ok" | "err" = "ok") => {
    setToast({ message, tone });
  }, []);

  useEffect(() => {
    if (!toast) return;
    const t = window.setTimeout(() => setToast(null), 4500);
    return () => window.clearTimeout(t);
  }, [toast]);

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

  const refreshAfterRun = useCallback(async () => {
    await loadNextSession();
    await loadDates();
    if (subTab === "stats") {
      await load();
    } else if (selectedDate) {
      await loadDaily(selectedDate);
    }
  }, [load, loadDaily, loadDates, loadNextSession, selectedDate, subTab]);

  const fetchRunStatus = useCallback(async (): Promise<PredictionRunStatus> => {
    const res = await fetch("/api/predictions/run-status");
    if (!res.ok) throw new Error(await res.text());
    return res.json() as Promise<PredictionRunStatus>;
  }, []);

  const applyRunStatus = useCallback(
    async (opts?: { toastOnFinish?: boolean }) => {
      const status = await fetchRunStatus();
      setRunning(Boolean(status.running));
      setRunTrigger(status.trigger || null);
      if (!status.running && opts?.toastOnFinish && pollToastPendingRef.current) {
        pollToastPendingRef.current = false;
        if (status.last_ok === true) {
          onError(null);
          showToast("T+1 预测已生成", "ok");
          await refreshAfterRun();
        } else if (status.last_message) {
          onError(status.last_message);
          showToast(status.last_message, "err");
          await refreshAfterRun();
        }
      }
      return status;
    },
    [fetchRunStatus, onError, refreshAfterRun, showToast],
  );

  const stopRunPolling = useCallback(() => {
    if (pollTimerRef.current != null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const startRunPolling = useCallback(() => {
    pollToastPendingRef.current = true;
    stopRunPolling();
    const tick = () => {
      void applyRunStatus({ toastOnFinish: true })
        .then((status) => {
          if (!status.running) {
            stopRunPolling();
          }
        })
        .catch(() => undefined);
    };
    void tick();
    pollTimerRef.current = window.setInterval(tick, RUN_POLL_MS);
  }, [applyRunStatus, stopRunPolling]);

  useEffect(() => {
    void applyRunStatus()
      .then((status) => {
        if (status.running) {
          startRunPolling();
        }
      })
      .catch(() => undefined);
    return () => {
      stopRunPolling();
    };
  }, [applyRunStatus, startRunPolling, stopRunPolling]);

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
    pollToastPendingRef.current = true;
    let keepPolling = false;
    try {
      const res = await fetch("/api/predictions/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}",
      });
      const raw = await res.text();
      let data: {
        skipped?: boolean;
        reason?: string;
        detail?: string;
        ok?: boolean;
        result?: { date?: string; target_date?: string };
      } = {};
      try {
        data = raw ? (JSON.parse(raw) as typeof data) : {};
      } catch {
        if (res.status === 409) {
          showToast("正在生成中", "err");
          keepPolling = true;
          startRunPolling();
          return;
        }
        keepPolling = true;
        startRunPolling();
        throw new Error(raw.slice(0, 240) || `HTTP ${res.status}`);
      }
      if (res.status === 409) {
        const detail = data.detail;
        showToast(typeof detail === "string" ? detail : "正在生成中", "err");
        keepPolling = true;
        startRunPolling();
        return;
      }
      if (!res.ok) {
        const detail = data.detail;
        throw new Error(
          typeof detail === "string" ? detail : raw.slice(0, 240) || `HTTP ${res.status}`,
        );
      }
      pollToastPendingRef.current = false;
      if (data.skipped) {
        onError(data.reason || "预测已跳过");
        showToast(data.reason || "预测已跳过", "err");
      } else {
        onError(null);
        const sd = data.result?.date || nextSession?.score_day || "—";
        const td = data.result?.target_date || nextSession?.target_date || "—";
        showToast(`已生成 ${sd} → ${td} 的 T+1 预测`, "ok");
      }
      await refreshAfterRun();
    } catch (e) {
      if (!keepPolling) {
        keepPolling = true;
        startRunPolling();
      }
      if (!(e instanceof Error && e.message.includes("正在生成"))) {
        onError(e instanceof Error ? e.message : String(e));
      }
    } finally {
      if (!keepPolling) {
        stopRunPolling();
        try {
          const status = await fetchRunStatus();
          setRunning(Boolean(status.running));
          setRunTrigger(status.trigger || null);
        } catch {
          setRunning(false);
          setRunTrigger(null);
        }
      }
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
            <PredictionRunControls
              running={running}
              runTrigger={runTrigger}
              onRun={() => void runNow()}
              nextSession={nextSession}
              loadingSession={loadingSession}
            />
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
                      <TH>操作</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {dailyItems.map((it: any) => {
                      const factors = (it.top_factors || it.contributions || []).slice(0, 3);
                      const ret1 = formatRetPct(it.ret_t1);
                      const ret5 = formatRetPct(it.ret_t5);
                      const factorText = formatFactorTop3(factors);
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
                          <TD className="text-right font-num">{formatScore(it.score)}</TD>
                          <TD className="text-[11px] text-muted">{factorText}</TD>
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
                          <TD>
                            <PredictionRowActions
                              it={it}
                              predictDate={it.predict_date || selectedDate || "—"}
                              onToast={showToast}
                            />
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
            近30日方向命中率（agent_predictions 已结算 T+1）· 每日预测 IC · 累计超额
          </p>
          {stats?.methodology ? (
            <p className="mt-1 max-w-3xl text-[11px] text-muted">{stats.methodology}</p>
          ) : null}
        </div>
        <PredictionRunControls
          running={running}
          runTrigger={runTrigger}
          onRun={() => void runNow()}
          nextSession={nextSession}
          loadingSession={loadingSession}
        />
      </div>

      {showScoreboardEmpty ? (
        <div className="rounded-[8px] border border-line bg-panel px-4 py-4 text-[13px] text-muted">
          <p className="text-ink">{diagMessage || "战绩暂无数据点，请先补齐收盘数据并运行卡片回检。"}</p>
          {diag ? (
            <p className="mt-2 font-num text-[11px]">
              source={diag.source ?? "agent_predictions"} · rows={diag.pred_rows ?? diag.pred_cards ?? 0} ·
              judged={diag.judged ?? 0} · pending={diag.pending_settle ?? diag.unreviewed ?? 0}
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
        <article
          className="rounded-[8px] border border-line bg-panel px-4 py-3"
          title={
            stats?.mean_abs_icir_source === "live_eval_fallback"
              ? "当前有效因子最新评估的平均 |ICIR|（存量行无快照时的实时口径）"
              : stats?.mean_abs_icir_source === "pit_snapshot"
                ? "预测落库当日的有效因子平均 |ICIR|（PIT 快照）"
                : undefined
          }
        >
          <p className="text-[11px] text-muted">历史平均 |ICIR|</p>
          <p className="font-num mt-1 text-[24px] text-ink">
            {stats?.mean_abs_icir == null ? "—" : Number(stats.mean_abs_icir).toFixed(3)}
          </p>
          <p className="text-[11px] text-muted">
            {stats?.mean_abs_icir_source === "live_eval_fallback"
              ? "实时评估口径"
              : stats?.mean_abs_icir_source === "pit_snapshot"
                ? "PIT 快照口径"
                : "复合权重来源"}
          </p>
        </article>
        <article className="rounded-[8px] border border-line bg-panel px-4 py-3">
          <p className="text-[11px] text-muted">最新预测日</p>
          <p className="font-num mt-1 text-[20px] text-ink">{latest?.prediction_date || "—"}</p>
          <p className="text-[11px] text-muted">目标日 {latest?.target_date || "—"} · {latest?.count || 0} 只</p>
        </article>
      </div>

      {stats?.by_direction || stats?.by_regime ? (
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
          {(
            [
              ["看多", stats?.by_direction?.long],
              ["看空", stats?.by_direction?.short],
              ["bull", stats?.by_regime?.bull],
              ["bear", stats?.by_regime?.bear],
            ] as const
          ).map(([label, block]) => (
            <article key={label} className="rounded-[8px] border border-line bg-panel px-4 py-3">
              <p className="text-[11px] text-muted">{label} 命中率</p>
              <p className="font-num mt-1 text-[20px] text-ink">
                {block?.hit_rate == null ? "—" : `${(Number(block.hit_rate) * 100).toFixed(0)}%`}
              </p>
              <p className="text-[11px] text-muted">
                {block?.hits ?? 0}/{block?.reviewed ?? 0}
              </p>
            </article>
          ))}
        </div>
      ) : null}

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
                  <TH>操作</TH>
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
                    <TD className="text-right font-num">{formatScore(it.score)}</TD>
                    <TD className="text-[12px] text-muted">
                      {formatFactorTop3((it.contributions || it.top_factors || []).slice(0, 3))}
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
                    <TD>
                      <PredictionRowActions
                        it={it}
                        predictDate={it.predict_date || latest?.prediction_date || "—"}
                        onToast={showToast}
                      />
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
      {toast ? (
        <PredictionToast message={toast.message} tone={toast.tone} onDismiss={() => setToast(null)} />
      ) : null}
    </div>
  );
}

