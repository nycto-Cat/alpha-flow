import { Badge, Banner, Button, Card } from "../../components/ui";
import type { TraceState, UiMessage } from "../../hooks/useSessionChat";

export const ROLE_META: Record<
  string,
  { label: string; bar: string; avatar: string }
> = {
  agent: { label: "研究助手", bar: "bg-accent", avatar: "研" },
  strategy_manager: { label: "策略经理", bar: "bg-accent", avatar: "策" },
  risk_officer: { label: "风控官", bar: "bg-up", avatar: "风" },
  quant_researcher: { label: "量化研究员", bar: "bg-info", avatar: "量" },
  data_analyst: { label: "数据分析师", bar: "bg-fresh", avatar: "数" },
  fundamental_researcher: { label: "基本面研究员", bar: "bg-warn", avatar: "基" },
  technical_analyst: { label: "技术分析师", bar: "bg-down", avatar: "技" },
  sentiment_monitor: { label: "舆情监控员", bar: "bg-info", avatar: "舆" },
};

function meta(role?: string | null) {
  return ROLE_META[role || ""] || ROLE_META.agent;
}

export function MessagePane({
  messages,
  streaming,
  connected,
  error,
  onSend,
  onAbort,
  onRegenerate,
}: {
  messages: UiMessage[];
  streaming: boolean;
  connected: boolean;
  error: string | null;
  onSend: (text: string) => void;
  onAbort: () => void;
  onRegenerate: () => void;
}) {
  return (
    <section className="flex min-w-0 flex-1 flex-col bg-base">
      <div className="flex h-12 items-center justify-between border-b border-line px-4">
        <div className="flex items-center gap-2 text-[13px] text-muted">
          <span>对话</span>
          <Badge tone={connected ? "fresh" : "stale"}>
            {connected ? "WS 已连接" : "重连中"}
          </Badge>
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" disabled={!streaming} onClick={onAbort}>
            中断
          </Button>
          <Button variant="secondary" size="sm" disabled={streaming} onClick={onRegenerate}>
            重新生成
          </Button>
        </div>
      </div>

      <div className="min-h-0 flex-1 space-y-3 overflow-auto px-4 py-4">
        {error ? (
          <Banner tone="up">
            <span>{error}</span>
          </Banner>
        ) : null}
        {messages.length === 0 ? (
          <p className="py-16 text-center text-[13px] text-muted">
            输入「分析一下 600519」观察多角色编排与风控门禁。
          </p>
        ) : null}
        {messages.map((m) => {
          if (m.role === "event" || (m.role === "tool" && !m.content)) return null;
          if (m.role === "system") {
            const veto = String(m.payload?.decision || "").toLowerCase() === "veto";
            return (
              <Banner key={m.id} tone={veto ? "up" : "fresh"}>
                {m.content}
              </Banner>
            );
          }
          if (m.role === "user") {
            return (
              <div key={m.id} className="flex justify-end">
                <div className="max-w-[75%] rounded-[8px] border border-line bg-elevated px-3 py-2 text-[14px] text-ink">
                  {m.content}
                </div>
              </div>
            );
          }
          if (m.role === "tool") {
            return (
              <Card key={m.id} className="max-w-[85%] hover:border-line">
                <details className="px-3 py-2">
                  <summary className="cursor-pointer text-[12px] text-muted">
                    工具 · {String(m.payload?.name || m.event_type || "tool")}
                  </summary>
                  <p className="mt-2 whitespace-pre-wrap text-[13px] text-ink">{m.content}</p>
                </details>
              </Card>
            );
          }
          const rm = meta(m.agent_role);
          return (
            <div key={m.id} className="flex gap-3">
              <div
                className={`mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-[6px] text-[11px] font-semibold text-base ${rm.bar}`}
                aria-hidden
              >
                {rm.avatar}
              </div>
              <div className={`w-1 shrink-0 rounded-full ${rm.bar}`} />
              <div className="min-w-0 flex-1">
                <div className="mb-1 flex items-center gap-2">
                  <span className="text-[12px] font-medium text-accent">{rm.label}</span>
                  {m.streaming ? <Badge tone="info">生成中</Badge> : null}
                </div>
                <div className="whitespace-pre-wrap text-[14px] leading-relaxed text-ink">
                  {m.content}
                  {m.streaming ? (
                    <span className="ml-0.5 inline-block h-3 w-1.5 animate-pulse bg-accent/80" />
                  ) : null}
                </div>
              </div>
            </div>
          );
        })}
      </div>

      <Composer disabled={streaming} onSend={onSend} />
    </section>
  );
}

function Composer({
  disabled,
  onSend,
}: {
  disabled: boolean;
  onSend: (text: string) => void;
}) {
  return (
    <form
      className="border-t border-line bg-panel p-3"
      onSubmit={(e) => {
        e.preventDefault();
        const fd = new FormData(e.currentTarget);
        const text = String(fd.get("q") || "");
        if (!text.trim()) return;
        onSend(text);
        e.currentTarget.form?.reset();
        e.currentTarget.reset();
      }}
    >
      <div className="flex gap-2">
        <textarea
          name="q"
          rows={2}
          disabled={disabled}
          placeholder="输入研究问题… 例：分析一下 600519"
          className="min-h-[64px] flex-1 resize-none rounded-[8px] border border-line bg-elevated px-3 py-2 text-[14px] text-ink outline-none placeholder:text-muted focus:border-accent-dim disabled:opacity-50"
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              e.currentTarget.form?.requestSubmit();
            }
          }}
        />
        <Button type="submit" disabled={disabled} className="self-end">
          发送
        </Button>
      </div>
    </form>
  );
}

export function TracePane({
  open,
  onToggle,
  trace,
}: {
  open: boolean;
  onToggle: () => void;
  trace: TraceState;
}) {
  const byRole = new Map<string, TraceState["steps"]>();
  for (const s of trace.steps) {
    const key = s.role || "unassigned";
    const list = byRole.get(key) || [];
    list.push(s);
    byRole.set(key, list);
  }

  if (!open) {
    return (
      <button
        type="button"
        onClick={onToggle}
        className="w-8 shrink-0 border-l border-line bg-panel text-[11px] text-muted hover:text-accent"
        style={{ writingMode: "vertical-rl" }}
      >
        本轮痕迹
      </button>
    );
  }
  return (
    <aside className="flex w-[280px] shrink-0 flex-col border-l border-line bg-panel">
      <div className="flex h-12 items-center justify-between border-b border-line px-3">
        <span className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
          本轮痕迹
        </span>
        <Button variant="ghost" size="sm" onClick={onToggle}>
          收起
        </Button>
      </div>
      <div className="min-h-0 flex-1 space-y-4 overflow-auto p-3">
        <div>
          <p className="mb-2 text-[11px] uppercase tracking-[0.05em] text-muted">
            执行计划（按角色）
          </p>
          {trace.steps.length === 0 ? (
            <p className="text-[12px] text-muted">等待策略经理拆解…</p>
          ) : (
            <div className="space-y-3">
              {[...byRole.entries()].map(([role, steps]) => (
                <div key={role}>
                  <div className="mb-1 flex items-center gap-2">
                    <span className={`h-1.5 w-1.5 rounded-full ${meta(role).bar}`} />
                    <span className="text-[12px] text-accent">{meta(role).label}</span>
                  </div>
                  <ol className="space-y-1.5 border-l border-line pl-3">
                    {steps.map((s) => (
                      <li key={s.id} className="flex items-start gap-2 text-[13px] text-ink">
                        <span className={s.done ? "text-fresh" : "text-muted"}>
                          {s.done ? "✓" : "○"}
                        </span>
                        <span>
                          {s.title}
                          {s.tool ? (
                            <span className="ml-1 text-[11px] text-muted">({s.tool})</span>
                          ) : null}
                        </span>
                      </li>
                    ))}
                  </ol>
                </div>
              ))}
            </div>
          )}
        </div>
        <div>
          <p className="mb-2 text-[11px] uppercase tracking-[0.05em] text-muted">工具调用</p>
          {trace.tools.length === 0 ? (
            <p className="text-[12px] text-muted">暂无</p>
          ) : (
            <ul className="space-y-2">
              {trace.tools.map((t, i) => (
                <li key={`${t.name}-${i}`}>
                  <Card className="p-2 hover:border-line">
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[12px] text-ink">
                        {t.role ? `${meta(t.role).label} · ` : ""}
                        {t.name}
                      </span>
                      <Badge tone={t.status === "running" ? "info" : "fresh"}>
                        {t.status}
                      </Badge>
                    </div>
                    {t.summary ? (
                      <p className="mt-1 text-[11px] text-muted">{t.summary}</p>
                    ) : null}
                  </Card>
                </li>
              ))}
            </ul>
          )}
        </div>
        {trace.cards.length > 0 ? (
          <div>
            <p className="mb-2 text-[11px] uppercase tracking-[0.05em] text-muted">分析卡片</p>
            <ul className="space-y-1">
              {trace.cards.map((c) => (
                <li key={c.id} className="text-[12px] text-ink">
                  <Badge tone="accent">{c.symbol || "card"}</Badge> {c.title}
                </li>
              ))}
            </ul>
          </div>
        ) : null}
        {trace.risk ? (
          <Banner tone={trace.risk.decision === "pass" ? "fresh" : "up"}>
            风控门禁：{trace.risk.decision}
            {trace.risk.reason ? ` · ${trace.risk.reason}` : ""}
          </Banner>
        ) : null}
      </div>
    </aside>
  );
}
