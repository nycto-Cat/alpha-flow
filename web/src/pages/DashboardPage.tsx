import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { IndexTickerBar } from "../components/IndexTickerBar";
import {
  Badge,
  Button,
  DemoDataBanner,
  QuoteCell,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "../components/ui";
import { useNotifyConnection } from "../hooks/useNotifyConnection";
import { formatCnClock, formatCnDateTimeShort } from "../lib/dataAsOf";
import { formatFactorTop3 } from "./predictions/formatters";

type Proactive = {
  id: string;
  title: string;
  body: string;
  read: boolean;
  created_at: string | null;
  session_id: string | null;
  role_id: string;
};

type Summary = {
  brief: Proactive | null;
  watchlist_count: number;
  pending_card_reviews: number;
  enabled_jobs: number;
  unread_proactive: number;
  growth_preview: { role_id: string; hit_rate: number; report: string }[];
  freshness: { category: string; status: string; source: string }[];
};

type WatchRow = {
  symbol: string;
  name: string | null;
  notes?: string | null;
};

type Quote = {
  symbol: string;
  name?: string | null;
  last?: number | null;
  change_pct?: number | null;
  data_asof?: string | null;
  source?: string;
  demo?: boolean;
  ok?: boolean;
};

export function DashboardPage() {
  const navigate = useNavigate();
  const { connected, status: notifyStatus, subscribe } = useNotifyConnection();
  const [summary, setSummary] = useState<Summary | null>(null);
  const [timeline, setTimeline] = useState<Proactive[]>([]);
  const [history, setHistory] = useState<Proactive[]>([]);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyLoaded, setHistoryLoaded] = useState(false);
  const [markingAll, setMarkingAll] = useState(false);
  const [watchlist, setWatchlist] = useState<WatchRow[]>([]);
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [anyDemo, setAnyDemo] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [predictions, setPredictions] = useState<{
    items: any[];
    prediction_date: string | null;
    target_date: string | null;
    disclaimer?: string;
  } | null>(null);

  const loadQuotes = useCallback(async (rows: WatchRow[]) => {
    if (rows.length === 0) {
      setQuotes({});
      setAnyDemo(false);
      return;
    }
    const syms = rows.map((r) => r.symbol).join(",");
    // Prefer board snapshot DB (ms) over live /api/quotes (N× network)
    let data: { items?: Quote[]; any_demo?: boolean; missing?: string[] } | null = null;
    try {
      const snapRes = await fetch(`/api/stocks/snapshots?symbols=${encodeURIComponent(syms)}`);
      if (snapRes.ok) {
        data = await snapRes.json();
      }
    } catch {
      data = null;
    }
    const missing = new Set((data?.missing || []).map(String));
    const got = new Set((data?.items || []).map((q) => String(q.symbol).replace(/\D/g, "").slice(-6)));
    const needLive = rows.filter((r) => {
      const code = r.symbol.replace(/\D/g, "").slice(-6);
      return missing.has(r.symbol) || !got.has(code);
    });
    if (needLive.length > 0) {
      try {
        const liveRes = await fetch(
          `/api/quotes?symbols=${encodeURIComponent(needLive.map((r) => r.symbol).join(","))}`,
        );
        if (liveRes.ok) {
          const live = await liveRes.json();
          data = {
            items: [...(data?.items || []), ...(live.items || [])],
            any_demo: Boolean(data?.any_demo) || Boolean(live.any_demo),
          };
        }
      } catch {
        /* keep snapshot-only */
      }
    }
    if (!data) {
      const res = await fetch(`/api/quotes?symbols=${encodeURIComponent(syms)}`);
      if (!res.ok) throw new Error(await res.text());
      data = await res.json();
    }
    const payload = data!;
    const map: Record<string, Quote> = {};
    for (const q of payload.items || []) {
      map[String(q.symbol).toUpperCase()] = q;
      map[String(q.symbol)] = q;
    }
    for (const r of rows) {
      const hit =
        map[r.symbol] ||
        map[r.symbol.toUpperCase()] ||
        (payload.items || []).find(
          (q: Quote) =>
            String(q.symbol).replace(/\D/g, "") === r.symbol.replace(/\D/g, ""),
        );
      if (hit) map[r.symbol] = hit;
    }
    setQuotes(map);
    setAnyDemo(Boolean(payload.any_demo));
  }, []);

  const refresh = useCallback(async () => {
    const workingP = fetch("/api/memory/working").then((r) => {
      if (!r.ok) throw new Error(r.statusText);
      return r.json();
    });
    // Start quotes as soon as watchlist is known — don't wait for summary/proactive
    const quotesP = workingP.then((w) => {
      const rows = (w.watchlist || []) as WatchRow[];
      setWatchlist(rows);
      return loadQuotes(rows);
    });
    const [s, p, , pred] = await Promise.all([
      fetch("/api/dashboard/summary").then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
      fetch("/api/proactive?today=true").then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
      quotesP,
      fetch("/api/predictions/latest").then((r) => (r.ok ? r.json() : null)).catch(() => null),
    ]);
    setSummary(s);
    setTimeline(p.items || []);
    setPredictions(pred);
    if (historyOpen) {
      const h = await fetch("/api/proactive?today=false&include_read=true&limit=40").then(
        (r) => {
          if (!r.ok) throw new Error(r.statusText);
          return r.json();
        },
      );
      setHistory((h.items || []).filter((m: Proactive) => m.read));
      setHistoryLoaded(true);
    }
  }, [historyOpen, loadQuotes]);

  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
  }, [refresh]);

  useEffect(() => {
    return subscribe((data) => {
      if (data.type === "proactive_message") {
        void refresh().catch(() => undefined);
      }
    });
  }, [refresh, subscribe]);

  const markRead = async (id: string) => {
    await fetch(`/api/proactive/${id}/read`, { method: "POST" });
    setTimeline((prev) => prev.filter((m) => m.id !== id));
    await refresh();
  };

  const markAllRead = async () => {
    setMarkingAll(true);
    try {
      await fetch("/api/proactive/read_all", { method: "POST" });
      setTimeline([]);
      setHistoryLoaded(false);
      await refresh();
    } finally {
      setMarkingAll(false);
    }
  };

  const toggleHistory = async () => {
    const next = !historyOpen;
    setHistoryOpen(next);
    if (next && !historyLoaded) {
      const h = await fetch("/api/proactive?today=false&include_read=true&limit=40").then(
        (r) => {
          if (!r.ok) throw new Error(r.statusText);
          return r.json();
        },
      );
      setHistory((h.items || []).filter((m: Proactive) => m.read));
      setHistoryLoaded(true);
    }
  };

  const addSymbol = async () => {
    const raw = window.prompt("添加自选股代码（如 600519）");
    if (!raw?.trim()) return;
    await fetch("/api/memory/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: raw.trim() }),
    });
    await refresh();
  };

  const removeSymbol = async (symbol: string) => {
    const ok = window.confirm(`确定将 ${symbol} 移出自选？`);
    if (!ok) return;
    const res = await fetch(`/api/memory/watchlist/${encodeURIComponent(symbol)}`, {
      method: "DELETE",
    });
    if (!res.ok) {
      window.alert("移除失败，请稍后重试");
      return;
    }
    await refresh();
  };

  const unread = summary?.unread_proactive ?? timeline.length;

  const cards = [
    {
      label: "今日简报",
      value: summary?.brief ? "已推送" : "待触发",
      hint: summary?.brief?.title || "开盘前简报任务",
    },
    {
      label: "自选异动",
      value: String(watchlist.length || summary?.watchlist_count || 0),
      hint: "工作记忆自选股数",
    },
    {
      label: "待回检卡片",
      value: String(summary?.pending_card_reviews ?? 0),
      hint: "未回检分析卡片",
    },
    {
      label: "运行中任务",
      value: String(summary?.enabled_jobs ?? 0),
      hint: "已启用定时任务",
    },
  ];

  return (
    <div className="w-full space-y-5">
      <IndexTickerBar />

      <div className="flex items-end justify-between gap-3">
        <div>
          <div className="flex flex-wrap items-center gap-2">
            <h1 className="text-page font-semibold text-ink">工作台</h1>
            <Badge
              tone={connected ? "fresh" : notifyStatus === "connecting" ? "warn" : "down"}
              title={
                connected
                  ? "通知 WebSocket 已连接，可实时接收主动推送"
                  : notifyStatus === "connecting"
                    ? "通知 WebSocket 连接中"
                    : "通知 WebSocket 已断开，正在自动重连"
              }
            >
              <span className="inline-flex items-center gap-1.5">
                <span
                  className={[
                    "inline-block h-1.5 w-1.5 rounded-full",
                    connected ? "bg-fresh" : "bg-down-source",
                    notifyStatus === "connecting" ? "animate-pulse" : "",
                  ].join(" ")}
                  aria-hidden
                />
                {connected
                  ? "WS 已连接"
                  : notifyStatus === "connecting"
                    ? "WS 连接中"
                    : "WS 已断开"}
              </span>
            </Badge>
          </div>
          <p className="mt-1 text-[13px] text-muted">
            主动消息经风控门禁后推送；行情数字旁标注数据截至时间。
          </p>
        </div>
        <Button variant="secondary" size="sm" onClick={() => void refresh()}>
          刷新
        </Button>
      </div>

      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {cards.map((card) => (
          <div
            key={card.label}
            className="rounded-[8px] border border-line bg-panel p-4 transition-colors duration-150 hover:border-accent-dim"
          >
            <p className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted">
              {card.label}
            </p>
            <p className="font-num mt-2 text-right text-[22px] text-ink">{card.value}</p>
            <p className="mt-2 truncate text-[12px] text-muted">{card.hint}</p>
          </div>
        ))}
      </div>

      <div className="rounded-[8px] border border-line bg-panel p-4">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
            明日预测清单
          </h2>
          <Link className="text-[12px] text-accent" to="/predictions">
            预测战绩
          </Link>
        </div>
        <p className="mt-1 text-[11px] text-muted">
          {predictions?.prediction_date
            ? `预测日 ${predictions.prediction_date} → 目标 ${predictions.target_date || "—"} · 模型预测仅供参考`
            : "等待 19:00「T+1 预测」任务；qlib 未更新时会跳过并告警"}
        </p>
        {(predictions?.items || []).length === 0 ? (
          <p className="mt-3 text-[13px] text-muted">暂无明日预测</p>
        ) : (
          <div className="mt-3 overflow-x-auto">
            <Table>
              <THead>
                <TR>
                  <TH>方向</TH>
                  <TH>代码</TH>
                  <TH>名称</TH>
                  <TH className="text-right">现价</TH>
                  <TH className="text-right">5日支撑</TH>
                  <TH className="text-right">分数</TH>
                  <TH>主要贡献因子</TH>
                </TR>
              </THead>
              <TBody>
                {(predictions?.items || []).slice(0, 30).map((it: any) => (
                  <TR
                    key={it.id}
                    className="cursor-pointer hover:bg-elevated/40"
                    onClick={() => navigate(`/stock/${encodeURIComponent(it.symbol)}`)}
                  >
                    <TD>
                      <Badge tone={it.side === "long" ? "up" : "down"}>
                        {it.view || it.side}
                      </Badge>
                    </TD>
                    <TD className="font-num text-accent">{it.symbol}</TD>
                    <TD className="text-[13px]">{it.name || "—"}</TD>
                    <TD className="text-right font-num">
                      {/* PIT snapshot (price_at_predict) or legacy card snapshot (last) */}
                      {it.price_at_predict != null
                        ? Number(it.price_at_predict).toFixed(2)
                        : it.last == null
                          ? "—"
                          : Number(it.last).toFixed(2)}
                    </TD>
                    <TD className="text-right font-num">
                      {/* PIT snapshot (support_5d) or legacy card snapshot (support_ma5) */}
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
                      {formatFactorTop3((it.contributions || it.top_factors || []).slice(0, 3))}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )}
      </div>

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="space-y-3 lg:col-span-2">
          <div className="rounded-[8px] border border-line bg-panel p-4">
            <div className="flex items-center justify-between gap-2">
              <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
                自选股看板
              </h2>
              <div className="flex gap-2">
                <Button variant="secondary" size="sm" onClick={() => void addSymbol()}>
                  添加
                </Button>
                <Link className="text-[12px] text-accent self-center" to="/paper">
                  模拟盘
                </Link>
              </div>
            </div>
            {anyDemo ? (
              <div className="mt-3">
                <DemoDataBanner />
              </div>
            ) : null}
            {watchlist.length === 0 ? (
              <p className="mt-3 text-[13px] text-muted">
                暂无自选。点「添加」或前往{" "}
                <Link className="text-accent" to="/chat">
                  会话
                </Link>{" "}
                分析标的。
              </p>
            ) : (
              <div className="mt-3 overflow-x-auto">
                <Table>
                  <THead>
                    <TR>
                      <TH>代码</TH>
                      <TH>名称</TH>
                      <TH className="text-right">最新价 / 涨跌</TH>
                      <TH>来源</TH>
                      <TH className="text-right">操作</TH>
                    </TR>
                  </THead>
                  <TBody>
                    {watchlist.map((row) => {
                      const q = quotes[row.symbol] || quotes[row.symbol.toUpperCase()];
                      return (
                        <TR
                          key={row.symbol}
                          className="cursor-pointer hover:bg-elevated/40"
                          onClick={() => navigate(`/stock/${encodeURIComponent(row.symbol)}`)}
                        >
                          <TD className="font-num text-accent">{row.symbol}</TD>
                          <TD>{q?.name || row.name || "—"}</TD>
                          <TD>
                            <QuoteCell
                              last={q?.last}
                              changePct={q?.change_pct}
                              dataAsOf={q?.data_asof}
                            />
                          </TD>
                          <TD>
                            {q?.demo ? (
                              <Badge tone="warn">demo</Badge>
                            ) : (
                              <span className="text-[11px] text-muted">
                                {String(q?.source || "—").slice(0, 24)}
                              </span>
                            )}
                          </TD>
                          <TD
                            className="text-right"
                            onClick={(e) => {
                              e.stopPropagation();
                            }}
                          >
                            <Button
                              variant="ghost"
                              size="sm"
                              onClick={() => void removeSymbol(row.symbol)}
                            >
                              移除
                            </Button>
                          </TD>
                        </TR>
                      );
                    })}
                  </TBody>
                </Table>
              </div>
            )}
          </div>
          <div className="rounded-[8px] border border-line bg-panel p-4">
            <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
              最近进化报告
            </h2>
            <ul className="mt-3 space-y-2">
              {(summary?.growth_preview || []).length === 0 ? (
                <li className="text-[13px] text-muted">暂无成长数据</li>
              ) : null}
              {(summary?.growth_preview || []).map((g) => (
                <li key={g.role_id} className="text-[13px] text-ink">
                  <span className="text-accent">{g.role_id}</span>
                  <span className="ml-2 font-num text-muted">
                    {(g.hit_rate * 100).toFixed(0)}%
                  </span>
                  <p className="text-[12px] text-muted">{g.report}</p>
                </li>
              ))}
            </ul>
          </div>
        </section>

        <aside className="rounded-[8px] border border-line bg-panel p-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
              主动消息
            </h2>
            <div className="flex items-center gap-2">
              {unread > 0 ? <Badge tone="accent">{unread} 未读</Badge> : null}
              <Button
                variant="secondary"
                size="sm"
                disabled={unread === 0 || markingAll}
                onClick={() => void markAllRead()}
              >
                {markingAll ? "处理中…" : "全部已读"}
              </Button>
            </div>
          </div>
          <ol className="mt-3 space-y-2">
            {timeline.length === 0 ? (
              <li className="py-8 text-center text-[13px] text-muted">暂无未读消息</li>
            ) : null}
            {timeline.map((m) => (
              <li
                key={m.id}
                className="rounded-[6px] border border-accent/40 bg-elevated px-3 py-2 shadow-[inset_3px_0_0_0_var(--color-accent)] transition-colors duration-150"
              >
                <div className="flex items-start justify-between gap-2">
                  <p className="text-[13px] text-ink">{m.title}</p>
                  <Badge tone="accent">未读</Badge>
                </div>
                <p className="mt-1 line-clamp-3 text-[12px] text-muted">{m.body}</p>
                <div className="mt-2 flex items-center justify-between gap-2">
                  <span className="text-[11px] text-muted">
                    {formatCnClock(m.created_at)} · {m.role_id}
                  </span>
                  <div className="flex gap-2">
                    {m.session_id ? (
                      <Link className="text-[11px] text-accent" to="/chat">
                        会话
                      </Link>
                    ) : null}
                    <button
                      type="button"
                      className="text-[11px] text-muted hover:text-ink"
                      onClick={() => void markRead(m.id)}
                    >
                      标为已读
                    </button>
                  </div>
                </div>
              </li>
            ))}
          </ol>

          <div className="mt-4 border-t border-line pt-3">
            <button
              type="button"
              className="text-[12px] text-muted hover:text-accent"
              onClick={() => void toggleHistory()}
            >
              {historyOpen ? "收起历史已读 ▴" : "查看历史已读 ▾"}
            </button>
            {historyOpen ? (
              <ol className="mt-2 max-h-64 space-y-2 overflow-auto">
                {history.length === 0 ? (
                  <li className="py-4 text-center text-[12px] text-muted">暂无已读记录</li>
                ) : null}
                {history.map((m) => (
                  <li
                    key={m.id}
                    className="rounded-[6px] border border-line/60 bg-base/40 px-3 py-2"
                  >
                    <p className="text-[12px] text-ink">{m.title}</p>
                    <p className="mt-1 line-clamp-2 text-[11px] text-muted">{m.body}</p>
                    <span className="mt-1 block text-[10px] text-muted">
                      {formatCnDateTimeShort(m.created_at)}
                    </span>
                  </li>
                ))}
              </ol>
            ) : null}
          </div>
        </aside>
      </div>
    </div>
  );
}
