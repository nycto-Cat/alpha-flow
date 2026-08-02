import { useEffect, useState, type ReactNode } from "react";
import { Link } from "react-router-dom";
import { Badge, Banner, Button, Card, CitationBadges, DemoDataBanner, Drawer } from "../../components/ui";
import { BacktestLinkPanel, FactorAttachPanel } from "../research/CaseEvidenceEnrich";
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

const STRATEGY_HINTS = ["策略回测", "回测年化", "组合建议", "仓位建议"];

const MSG_TOKEN_RE = /(#[A-Za-z]{0,2}\d{4,6}|\b[0-9a-f]{32}\b)/gi;

/** Resolve 32-hex analysis card IDs: verified → clickable title chip; missing → warn chip. */
function CardIdChip({ id }: { id: string }) {
  const [state, setState] = useState<"loading" | "found" | "missing">("loading");
  const [title, setTitle] = useState<string>("");
  useEffect(() => {
    let cancelled = false;
    const norm = id.toLowerCase();
    void fetch(`/api/memory/cards?id=${encodeURIComponent(norm)}&limit=5`)
      .then((r) => (r.ok ? r.json() : Promise.reject(new Error(r.statusText))))
      .then((data: { items?: Array<{ id?: string; title?: string }> }) => {
        if (cancelled) return;
        const hit = (data.items || []).find(
          (c) => String(c.id || "").toLowerCase() === norm,
        );
        if (hit) {
          setTitle(String(hit.title || "").trim() || norm.slice(0, 8));
          setState("found");
        } else {
          setState("missing");
        }
      })
      .catch(() => {
        if (!cancelled) setState("missing");
      });
    return () => {
      cancelled = true;
    };
  }, [id]);

  if (state === "loading") {
    return <span className="font-mono text-[12px] text-muted">{id.slice(0, 8)}…</span>;
  }
  if (state === "missing") {
    return (
      <Badge
        tone="warn"
        title="该引用可能为模型编造，已由风控门禁记录"
      >
        未验证卡片 {id.slice(0, 8)}（不存在）
      </Badge>
    );
  }
  return (
    <Link
      to={`/memory?card=${encodeURIComponent(id.toLowerCase())}`}
      className="mx-0.5 inline-flex items-center rounded-[4px] border border-accent/40 bg-accent/10 px-1.5 py-0.5 text-[11px] text-accent hover:bg-accent/20"
      title={`打开分析卡片 ${id}`}
    >
      {title}
    </Link>
  );
}

/** Link #600519 tags to stock page; 32-hex card IDs to Memory cards drawer. */
function linkifyMessageContent(text: string): ReactNode {
  const parts = text.split(MSG_TOKEN_RE);
  return parts.map((part, i) => {
    if (!part) return null;
    const sym = part.match(/^#([A-Za-z]{0,2})(\d{4,6})$/);
    if (sym) {
      const code = sym[2].padStart(6, "0").slice(-6);
      return (
        <Link
          key={i}
          to={`/stock/${encodeURIComponent(code)}`}
          className="font-num text-accent hover:underline"
        >
          {part}
        </Link>
      );
    }
    if (/^[0-9a-f]{32}$/i.test(part)) {
      return <CardIdChip key={i} id={part.toLowerCase()} />;
    }
    return <span key={i}>{part}</span>;
  });
}

function meta(role?: string | null) {
  return ROLE_META[role || ""] || ROLE_META.agent;
}

function hasStrategyHint(text: string) {
  return STRATEGY_HINTS.some((h) => text.includes(h));
}

function showUntestedBadge(m: UiMessage) {
  const p = m.payload || {};
  if (p.backtest_id) return false;
  if (p.backtest_status === "untested") return true;
  if (p.is_strategy || p.is_selection) return true;
  return hasStrategyHint(m.content || "");
}

export function MessagePane({
  messages,
  streaming,
  connected,
  error,
  onSend,
  onAbort,
  onRegenerate,
  onOpenEvidence,
}: {
  messages: UiMessage[];
  streaming: boolean;
  connected: boolean;
  error: string | null;
  onSend: (text: string) => void;
  onAbort: () => void;
  onRegenerate: () => void;
  onOpenEvidence?: (caseId: string) => void;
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
                  {linkifyMessageContent(m.content)}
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
          const caseId = m.payload?.selection_case_id
            ? String(m.payload.selection_case_id)
            : null;
          const stale = Boolean(m.payload?.data_stale) || m.content.startsWith("⚠️ 数据可能过期");
          const staleReason =
            typeof m.payload?.data_stale_reason === "string"
              ? String(m.payload.data_stale_reason)
              : null;
          const asofBadge =
            typeof m.payload?.data_asof_badge === "string"
              ? String(m.payload.data_asof_badge)
              : null;
          const demoData = Boolean(m.payload?.demo_data);
          const untested = showUntestedBadge(m);
          const citations = Array.isArray(m.payload?.citations)
            ? (m.payload!.citations as Array<{ source: string; data_asof?: string | null }>)
            : undefined;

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
                {demoData ? (
                  <div className="mb-2">
                    <DemoDataBanner />
                  </div>
                ) : null}
                {stale ? (
                  <div className="mb-2">
                    <Banner tone="warn">
                      数据可能过期
                      {staleReason ? `：${staleReason}` : ""}
                    </Banner>
                  </div>
                ) : asofBadge ? (
                  <div className="mb-2">
                    <Badge tone="muted" title="非交易时段，引用最近收盘数据">
                      {asofBadge}
                    </Badge>
                  </div>
                ) : null}
                <div className="mb-1 flex flex-wrap items-center gap-2">
                  <span className="text-[12px] font-medium text-accent">{rm.label}</span>
                  {m.streaming ? <Badge tone="info">生成中</Badge> : null}
                  {untested && !m.streaming ? <Badge tone="muted">未回测</Badge> : null}
                  {caseId && !m.streaming ? (
                    <Button
                      variant="secondary"
                      size="sm"
                      onClick={() => onOpenEvidence?.(caseId)}
                    >
                      查看证据链
                    </Button>
                  ) : null}
                </div>
                <div className="whitespace-pre-wrap text-[14px] leading-relaxed text-ink">
                  {linkifyMessageContent(m.content)}
                  {m.streaming ? (
                    <span className="ml-0.5 inline-block h-3 w-1.5 animate-pulse bg-accent/80" />
                  ) : null}
                </div>
                {!m.streaming ? (
                  <CitationBadges citations={citations} text={m.content} />
                ) : null}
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
                  {c.symbol ? (
                    <Link to={`/stock/${encodeURIComponent(c.symbol)}`}>
                      <Badge tone="accent">{c.symbol}</Badge>
                    </Link>
                  ) : (
                    <Badge tone="accent">card</Badge>
                  )}{" "}
                  {c.title}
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

/** Evidence-chain drawer used from chat "查看证据链". */
export function EvidenceCaseDrawer({
  caseId,
  onClose,
}: {
  caseId: string | null;
  onClose: () => void;
}) {
  const [detail, setDetail] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    if (!caseId) {
      setDetail(null);
      return;
    }
    setErr(null);
    void (async () => {
      const res = await fetch(`/api/research/cases/${caseId}`);
      if (!res.ok) throw new Error(await res.text());
      setDetail(await res.json());
    })().catch((e: Error) => setErr(e.message));
  }, [caseId]);

  const layers = detail?.completeness?.layers || {};

  const handleUpdated = (updated: any) => {
    setDetail(updated);
    setErr(null);
  };

  const factorBody = detail ? (
    <div key="f" className="space-y-2">
      {layers.factors ? (
        <ul className="text-[13px] text-ink">
          {(detail.factors || []).map((f: any) => (
            <li key={f.id}>{f.name || f.id}</li>
          ))}
        </ul>
      ) : (
        <p className="text-[12px] text-muted">本环节缺失：支撑因子</p>
      )}
      {caseId ? (
        <FactorAttachPanel
          caseId={caseId}
          detail={detail}
          onUpdated={handleUpdated}
          onError={setErr}
        />
      ) : null}
    </div>
  ) : null;

  const backtestBody = detail ? (
    <div key="b" className="space-y-2">
      {layers.backtest ? (
        detail.backtest?.missing ? (
          <p className="text-[13px] text-ink">回测 {detail.backtest_id} 缺失</p>
        ) : (
          <BacktestLinkPanel
            caseId={caseId!}
            detail={detail}
            onUpdated={handleUpdated}
            onError={setErr}
          />
        )
      ) : (
        <>
          <p className="text-[12px] text-muted">本环节缺失：回测记录（未回测）</p>
          {caseId ? (
            <BacktestLinkPanel
              caseId={caseId}
              detail={detail}
              onUpdated={handleUpdated}
              onError={setErr}
            />
          ) : null}
        </>
      )}
    </div>
  ) : null;

  return (
    <Drawer
      open={!!caseId}
      title={detail ? `证据链 · ${detail.symbol}` : "证据链"}
      onClose={onClose}
      width={460}
    >
      {err ? <Banner tone="up">{err}</Banner> : null}
      {!detail && !err ? <p className="text-[13px] text-muted">加载中…</p> : null}
      {detail ? (
        <div className="space-y-3">
          {(
            [
              ["结论", layers.conclusion, <p key="c" className="text-[14px] text-ink"><Badge tone="accent">{detail.stance}</Badge> {detail.symbol}</p>],
              ["逻辑", layers.thesis, <p key="t" className="whitespace-pre-wrap text-[13px] text-ink">{detail.thesis}</p>],
              [
                "证据卡片",
                layers.evidence_cards,
                <ul key="e" className="space-y-1 text-[12px] text-ink">
                  {(detail.evidence_cards || []).map((c: any) => (
                    <li key={c.id}>{c.missing ? `缺失 ${c.id}` : c.title}</li>
                  ))}
                </ul>,
              ],
              [
                "因子",
                layers.factors,
                factorBody,
              ],
              [
                "回测",
                layers.backtest,
                backtestBody,
              ],
              [
                "风险",
                layers.risks,
                <ul key="r" className="list-disc pl-4 text-[13px] text-ink">
                  {(detail.risks || []).map((r: string, i: number) => (
                    <li key={i}>{r}</li>
                  ))}
                </ul>,
              ],
            ] as [string, boolean, ReactNode][]
          ).map(([title, ok, body]) => (
            <section
              key={title}
              className={[
                "rounded-[8px] border px-3 py-3",
                ok ? "border-line bg-elevated" : "border-line/60 bg-base opacity-70",
              ].join(" ")}
            >
              <h3 className="mb-2 text-[11px] font-semibold uppercase tracking-[0.06em] text-muted">
                {title}
                {!ok ? <span className="ml-2 text-warn">缺失</span> : null}
              </h3>
              {ok || title === "因子" || title === "回测" ? body : <p className="text-[12px] text-muted">本环节缺失</p>}
            </section>
          ))}
        </div>
      ) : null}
    </Drawer>
  );
}
