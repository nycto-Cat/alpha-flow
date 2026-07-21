import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { Badge, Button } from "../components/ui";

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

export function DashboardPage() {
  const [summary, setSummary] = useState<Summary | null>(null);
  const [timeline, setTimeline] = useState<Proactive[]>([]);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const [s, p] = await Promise.all([
      fetch("/api/dashboard/summary").then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
      fetch("/api/proactive?today=true").then((r) => {
        if (!r.ok) throw new Error(r.statusText);
        return r.json();
      }),
    ]);
    setSummary(s);
    setTimeline(p.items || []);
  }, []);

  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/notify`);
    ws.onmessage = (ev) => {
      try {
        const data = JSON.parse(ev.data);
        if (data.type === "proactive_message") {
          void refresh();
        }
      } catch {
        /* ignore */
      }
    };
    const ping = window.setInterval(() => {
      if (ws.readyState === WebSocket.OPEN) ws.send("ping");
    }, 25000);
    return () => {
      window.clearInterval(ping);
      ws.close();
    };
  }, [refresh]);

  const markRead = async (id: string) => {
    await fetch(`/api/proactive/${id}/read`, { method: "POST" });
    await refresh();
  };

  const cards = [
    {
      label: "今日简报",
      value: summary?.brief ? "已推送" : "待触发",
      hint: summary?.brief?.title || "开盘前简报任务",
    },
    {
      label: "自选异动",
      value: String(summary?.watchlist_count ?? 0),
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
    <div className="mx-auto max-w-6xl space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">工作台</h1>
          <p className="mt-1 text-[13px] text-muted">
            主动消息经风控门禁后推送；未读在时间线高亮。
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

      <div className="grid gap-4 lg:grid-cols-3">
        <section className="space-y-3 lg:col-span-2">
          <div className="rounded-[8px] border border-line bg-panel p-4">
            <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
              自选股看板
            </h2>
            <p className="mt-3 text-[13px] text-muted">
              共 {summary?.watchlist_count ?? 0} 只。前往{" "}
              <Link className="text-accent" to="/memory">
                记忆
              </Link>{" "}
              或{" "}
              <Link className="text-accent" to="/chat">
                会话
              </Link>{" "}
              发起分析。
            </p>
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
          <div className="flex items-center justify-between">
            <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
              今日主动消息
            </h2>
            {(summary?.unread_proactive || 0) > 0 ? (
              <Badge tone="accent">{summary?.unread_proactive} 未读</Badge>
            ) : null}
          </div>
          <ol className="mt-3 space-y-2">
            {timeline.length === 0 ? (
              <li className="py-8 text-center text-[13px] text-muted">
                暂无推送。在「任务」页创建每分钟测试 job 或点立即执行。
              </li>
            ) : null}
            {timeline.map((m) => (
              <li
                key={m.id}
                className={[
                  "rounded-[6px] border px-3 py-2 transition-colors duration-150",
                  m.read
                    ? "border-line/60 bg-base/40"
                    : "border-accent/40 bg-elevated shadow-[inset_3px_0_0_0_#c9a86a]",
                ].join(" ")}
              >
                <div className="flex items-start justify-between gap-2">
                  <p className="text-[13px] text-ink">{m.title}</p>
                  {!m.read ? <Badge tone="accent">未读</Badge> : null}
                </div>
                <p className="mt-1 line-clamp-3 text-[12px] text-muted">{m.body}</p>
                <div className="mt-2 flex items-center justify-between gap-2">
                  <span className="text-[11px] text-muted">
                    {String(m.created_at || "").slice(11, 19)} · {m.role_id}
                  </span>
                  <div className="flex gap-2">
                    {m.session_id ? (
                      <Link className="text-[11px] text-accent" to="/chat">
                        会话
                      </Link>
                    ) : null}
                    {!m.read ? (
                      <button
                        type="button"
                        className="text-[11px] text-muted hover:text-ink"
                        onClick={() => void markRead(m.id)}
                      >
                        标为已读
                      </button>
                    ) : null}
                  </div>
                </div>
              </li>
            ))}
          </ol>
        </aside>
      </div>
    </div>
  );
}
