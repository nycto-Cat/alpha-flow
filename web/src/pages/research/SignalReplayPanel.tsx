/**
 * Signal-layer mechanical replay (candidate pool as-of + equal-weight TopK, no LLM).
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import ReactECharts from "echarts-for-react";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { Badge, Button, Card } from "../../components/ui";
import { useThemeTokens } from "../../styles/tokens";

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
  };
  equity_series?: { trade_date: string; equity: number }[];
  benchmark_series?: { trade_date: string; equity: number }[];
  recent_daily?: SignalDaily[];
  daily?: SignalDaily[];
  daily_total?: number;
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
  }[];
  pool?: string[];
};

function pct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${(v * 100).toFixed(2)}%`;
}

export function SignalReplayPanel({ onError }: { onError: (e: string | null) => void }) {
  const { tokens } = useThemeTokens();
  const [runs, setRuns] = useState<SignalRun[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => readStoredPageSize(20));
  const [selected, setSelected] = useState<SignalRun | null>(null);
  const [loading, setLoading] = useState(false);
  const [start, setStart] = useState("2025-10-01");
  const [end, setEnd] = useState("2026-07-24");
  const [topK, setTopK] = useState(4);
  const [initialCash, setInitialCash] = useState(10000);
  const [runningId, setRunningId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [dailyPage, setDailyPage] = useState(1);
  const [dailyPageSize, setDailyPageSize] = useState(() => readStoredPageSize(20));

  const loadList = useCallback(async () => {
    setLoading(true);
    try {
      const qs = new URLSearchParams({ page: String(page), page_size: String(pageSize) });
      const res = await fetch(`/api/research/signal-replay?${qs}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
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
        const res = await fetch(`/api/research/signal-replay/${encodeURIComponent(id)}?${qs}`);
        if (!res.ok) throw new Error(await res.text());
        const data = (await res.json()) as SignalRun;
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
    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const res = await fetch(`/api/research/signal-replay/${encodeURIComponent(runningId)}`);
          if (!res.ok) return;
          const data = (await res.json()) as SignalRun;
          if (data.status === "done" || data.status === "failed") {
            setRunningId(null);
            await loadList();
            await openRun(runningId);
          }
        } catch {
          /* ignore poll errors */
        }
      })();
    }, 2500);
    return () => window.clearInterval(timer);
  }, [runningId, loadList, openRun]);

  const kickOff = async () => {
    try {
      const res = await fetch("/api/research/signal-replay", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start,
          end,
          top_k: topK,
          initial_cash: initialCash,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      const rid = String(data.run_id || "");
      if (!rid) throw new Error("missing run_id");
      setRunningId(rid);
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

  return (
    <div className="space-y-4 rounded-[8px] border border-line bg-panel/40 p-4">
      <div>
        <h3 className="text-[14px] font-medium text-ink">信号层回放</h3>
        <p className="mt-1 text-[12px] text-muted">
          候选池 as-of 逐日重建（composite ∩ 非流出 ∩ 无背离）+ 等权 TopK 机械交易，无 LLM。
        </p>
      </div>

      <div className="flex flex-wrap items-end gap-3">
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
        <label className="text-[12px] text-muted">
          初始资金
          <input
            type="number"
            min={1000}
            step={1000}
            value={initialCash}
            onChange={(e) => setInitialCash(Number(e.target.value))}
            className="ml-1 w-24 rounded border border-line bg-elevated px-2 py-1 font-num text-ink"
          />
        </label>
        <Button size="sm" disabled={Boolean(runningId)} onClick={() => void kickOff()}>
          {runningId ? "运行中…" : "启动回放"}
        </Button>
      </div>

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
                      {r.status || "—"}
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
            <Badge tone={selected.status === "done" ? "fresh" : "muted"}>
              {selected.status}
            </Badge>
            <span className="text-[12px] text-muted font-num">
              {selected.params?.start} — {selected.params?.end}
            </span>
          </div>

          {selected.status === "failed" && selected.summary?.error ? (
            <p className="rounded border border-down/30 bg-down/10 px-3 py-2 text-[12px] text-down">
              {selected.summary.error}
            </p>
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

          {(selected.equity_series?.length || 0) > 1 ? (
            <Card className="p-3">
              <p className="mb-2 text-[13px] font-medium text-ink">净值曲线 vs 沪深300</p>
              <ReactECharts option={chartOption} style={{ height: 280 }} notMerge lazyUpdate />
            </Card>
          ) : null}

          {(selected.recent_daily?.length || selected.daily?.length) ? (
            <Card className="p-3">
              <p className="mb-2 text-[13px] font-medium text-ink">逐日持仓与成交</p>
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
                    {(selected.daily?.length ? selected.daily : selected.recent_daily || []).map(
                      (d) => (
                        <tr key={d.trade_date} className="border-b border-line/60 align-top">
                          <td className="py-1.5 pr-2 font-num">{d.trade_date}</td>
                          <td className="py-1.5 pr-2 text-right font-num">
                            {d.equity.toLocaleString("zh-CN", { maximumFractionDigits: 2 })}
                          </td>
                          <td className="py-1.5 pr-2 text-[11px] text-muted">
                            {(d.pool || []).slice(0, 6).join(", ")}
                            {(d.pool || []).length > 6 ? ` +${(d.pool || []).length - 6}` : ""}
                          </td>
                          <td className="py-1.5 pr-2 text-[11px]">
                            {(d.trades || []).map((t, i) => (
                              <div key={`${d.trade_date}-${i}`}>
                                {t.side} {t.symbol} ×{t.quantity} @{t.price}
                              </div>
                            ))}
                            {(d.trades || []).length === 0 ? "—" : null}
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
              {selected.daily_total != null && selected.daily_total > (selected.daily?.length || 0) ? (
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
