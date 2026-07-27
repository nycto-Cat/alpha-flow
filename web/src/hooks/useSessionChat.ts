import { useCallback, useEffect, useRef, useState } from "react";
import {
  createSession,
  deleteSession,
  bulkDeleteSessions,
  getSession,
  getSnapshot,
  listSessions,
  type ChatMessage,
  type SessionBrief,
  type StreamEvent,
  wsUrl,
} from "../lib/api";
import { useTypewriter } from "./useTypewriter";

export type UiMessage = {
  id: string;
  role: "user" | "assistant" | "system" | "tool" | "event";
  content: string;
  agent_role?: string | null;
  event_type?: string | null;
  payload?: Record<string, unknown>;
  streaming?: boolean;
};

export type TraceState = {
  steps: Array<{
    id: number;
    title: string;
    role?: string | null;
    tool?: string | null;
    done?: boolean;
  }>;
  tools: Array<{
    name: string;
    role?: string;
    status: string;
    summary?: string;
    arguments?: unknown;
  }>;
  risk?: { decision: string; reason?: string };
  cards: Array<{ id: string; title: string; symbol?: string }>;
};

function applyResearchMeta(messages: UiMessage[], meta: Record<string, unknown>): UiMessage[] {
  // Attach to the latest strategy_manager (or last assistant) bubble
  let target = -1;
  for (let i = messages.length - 1; i >= 0; i -= 1) {
    const m = messages[i];
    if (m.role === "assistant" && (m.agent_role === "strategy_manager" || target < 0)) {
      target = i;
      if (m.agent_role === "strategy_manager") break;
    }
  }
  if (target < 0) return messages;
  return messages.map((m, i) =>
    i === target
      ? {
          ...m,
          payload: {
            ...(m.payload || {}),
            ...meta,
            citations: mergeCitations(
              (m.payload?.citations as Array<{ source: string; data_asof?: string | null }>) || [],
              (meta.citations as Array<{ source: string; data_asof?: string | null }>) || [],
            ),
          },
        }
      : m,
  );
}

function mergeCitations(
  a: Array<{ source: string; data_asof?: string | null }>,
  b: Array<{ source: string; data_asof?: string | null }>,
) {
  const out = [...a];
  for (const c of b) {
    if (!c?.source) continue;
    if (out.some((x) => x.source === c.source && x.data_asof === c.data_asof)) continue;
    out.push(c);
  }
  return out;
}

function hydrateResearchMeta(messages: UiMessage[]): UiMessage[] {
  let meta: Record<string, unknown> | null = null;
  const citations: Array<{ source: string; data_asof?: string | null }> = [];
  for (const m of messages) {
    if (m.event_type === "research_meta" && m.payload) {
      meta = m.payload;
    }
    if (m.event_type === "tool_result" && m.payload?.source) {
      citations.push({
        source: String(m.payload.source),
        data_asof: m.payload.data_asof ? String(m.payload.data_asof) : null,
      });
    }
    if (m.event_type === "case_new") {
      const c = (m.payload?.case || {}) as Record<string, unknown>;
      meta = {
        ...(meta || {}),
        selection_case_id: c.id,
        backtest_id: c.backtest_id ?? null,
        backtest_status: c.backtest_id ? "tested" : "untested",
        is_selection: true,
      };
    }
  }
  if (!meta && citations.length === 0) return messages;
  return applyResearchMeta(
    messages.filter((m) => m.event_type !== "research_meta"),
    { ...(meta || {}), citations },
  );
}

function toUi(msg: ChatMessage): UiMessage {
  return {
    id: msg.id,
    role: (msg.role as UiMessage["role"]) || "event",
    content: msg.content,
    agent_role: msg.agent_role,
    event_type: msg.event_type,
    payload: msg.payload,
  };
}

export function useSessionChat() {
  const [sessions, setSessions] = useState<SessionBrief[]>([]);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [messages, setMessages] = useState<UiMessage[]>([]);
  const [trace, setTrace] = useState<TraceState>({ steps: [], tools: [], cards: [] });
  const [streaming, setStreaming] = useState(false);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const wsRef = useRef<WebSocket | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const streamMsgIdRef = useRef<string | null>(null);
  const reconnectTimer = useRef<number | null>(null);
  const intentionalCloseRef = useRef(false);
  const { displayed, enqueue, reset, flush } = useTypewriter(3);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  // Mirror typewriter into the streaming assistant bubble (displayed only — not WS deps)
  useEffect(() => {
    const id = streamMsgIdRef.current;
    if (!id) return;
    setMessages((prev) =>
      prev.map((m) => (m.id === id ? { ...m, content: displayed } : m)),
    );
  }, [displayed]);

  const refreshSessions = useCallback(async (q?: string) => {
    const res = await listSessions(q);
    setSessions(res.items);
  }, []);

  const loadSession = useCallback(
    async (id: string) => {
      const detail = await getSession(id);
      setSessionId(id);
      setMessages(hydrateResearchMeta(detail.messages.map(toUi)));
      setTrace({ steps: [], tools: [], cards: [] });
      reset();
      streamMsgIdRef.current = null;
      // Rebuild light trace from stored events
      const steps: TraceState["steps"] = [];
      const tools: TraceState["tools"] = [];
      const cards: TraceState["cards"] = [];
      for (const m of detail.messages) {
        if (m.event_type === "plan") {
          const raw = (m.payload?.steps as TraceState["steps"]) || [];
          steps.push(...raw.map((s) => ({ ...s, done: true })));
        }
        if (m.event_type === "tool_call") {
          tools.push({
            name: String(m.payload?.name || ""),
            role: String(m.payload?.role || ""),
            status: "done",
            arguments: m.payload?.arguments,
          });
        }
        if (m.event_type === "tool_result") {
          const name = String(m.payload?.name || "");
          const last = [...tools].reverse().find((t) => t.name === name && t.status !== "done");
          if (last) {
            last.status = "done";
            last.summary = String(m.payload?.summary || m.content || "");
          } else {
            tools.push({
              name,
              status: "done",
              summary: String(m.payload?.summary || m.content || ""),
            });
          }
        }
        if (m.event_type === "card_new") {
          const card = (m.payload?.card || {}) as { id?: string; title?: string; symbol?: string };
          if (card.id) {
            cards.push({
              id: String(card.id),
              title: String(card.title || "分析卡片"),
              symbol: card.symbol,
            });
          }
        }
      }
      setTrace({ steps, tools, cards });
    },
    [reset],
  );

  const handleEvent = useCallback(
    (ev: StreamEvent) => {
      const payload = ev.payload || {};
      if (ev.session_id && ev.session_id !== sessionIdRef.current) {
        setSessionId(ev.session_id);
      }
      switch (ev.type) {
        case "session_start":
          if (ev.session_id) setSessionId(ev.session_id);
          setStreaming(true);
          setError(null);
          setTrace({ steps: [], tools: [], cards: [] });
          reset();
          streamMsgIdRef.current = null;
          break;
        case "role_start": {
          flush();
          const rid = `stream-${Date.now()}-${payload.role || "role"}`;
          streamMsgIdRef.current = rid;
          reset();
          setMessages((prev) => [
            ...prev.map((m) => (m.streaming ? { ...m, streaming: false } : m)),
            {
              id: rid,
              role: "assistant",
              content: "",
              agent_role: String(payload.role || "agent"),
              streaming: true,
            },
          ]);
          break;
        }
        case "role_end":
          flush();
          setMessages((prev) =>
            prev.map((m) =>
              m.id === streamMsgIdRef.current ? { ...m, streaming: false } : m,
            ),
          );
          break;
        case "plan": {
          const steps = (payload.steps as TraceState["steps"]) || [];
          setTrace((t) => ({ ...t, steps: steps.map((s) => ({ ...s, done: false })) }));
          break;
        }
        case "token": {
          const phase = String(payload.phase || "answer");
          if (phase === "answer" || phase === "stage_conclusion" || phase === "plan" || phase === "risk") {
            enqueue(String(payload.text || ""));
          }
          break;
        }
        case "tool_call":
          setTrace((t) => ({
            ...t,
            tools: [
              ...t.tools,
              {
                name: String(payload.name || ""),
                role: String(payload.role || ""),
                status: "running",
                arguments: payload.arguments,
              },
            ],
            steps: t.steps.map((s) =>
              !s.done && (s.tool === payload.name || s.role === payload.role)
                ? { ...s, done: true }
                : s,
            ),
          }));
          break;
        case "tool_result":
          setTrace((t) => {
            const tools = [...t.tools];
            for (let i = tools.length - 1; i >= 0; i -= 1) {
              if (tools[i].name === payload.name && tools[i].status === "running") {
                tools[i] = {
                  ...tools[i],
                  status: "done",
                  summary: String(payload.summary || ""),
                };
                break;
              }
            }
            return { ...t, tools };
          });
          if (payload.source) {
            const cite = {
              source: String(payload.source),
              data_asof: payload.data_asof ? String(payload.data_asof) : null,
            };
            setMessages((prev) => {
              const id = streamMsgIdRef.current;
              if (!id) {
                return applyResearchMeta(prev, { citations: [cite] });
              }
              return prev.map((m) =>
                m.id === id
                  ? {
                      ...m,
                      payload: {
                        ...(m.payload || {}),
                        citations: mergeCitations(
                          (m.payload?.citations as Array<{
                            source: string;
                            data_asof?: string | null;
                          }>) || [],
                          [cite],
                        ),
                      },
                    }
                  : m,
              );
            });
          }
          break;
        case "risk_gate":
          setTrace((t) => ({
            ...t,
            risk: {
              decision: String(payload.decision || ""),
              reason: String(payload.reason || ""),
            },
          }));
          setMessages((prev) => [
            ...prev,
            {
              id: `risk-${Date.now()}`,
              role: "system",
              content: `风控门禁：${payload.decision}${payload.reason ? ` — ${payload.reason}` : ""}`,
              agent_role: "risk_officer",
              event_type: "risk_gate",
              payload,
            },
          ]);
          break;
        case "card_new": {
          const card = (payload.card || {}) as { id?: string; title?: string; symbol?: string };
          if (card.id) {
            setTrace((t) => ({
              ...t,
              cards: [
                ...t.cards,
                {
                  id: String(card.id),
                  title: String(card.title || "分析卡片"),
                  symbol: card.symbol,
                },
              ],
            }));
          }
          break;
        }
        case "case_new": {
          const c = (payload.case || {}) as Record<string, unknown>;
          setMessages((prev) =>
            applyResearchMeta(prev, {
              selection_case_id: c.id,
              backtest_id: c.backtest_id ?? null,
              backtest_status: c.backtest_id ? "tested" : "untested",
              is_selection: true,
              data_stale: Boolean((c.meta as { data_stale?: boolean } | undefined)?.data_stale),
              data_stale_reason: (c.meta as { data_stale_reason?: string } | undefined)
                ?.data_stale_reason,
              data_asof_badge: (c.meta as { data_asof_badge?: string } | undefined)
                ?.data_asof_badge,
            }),
          );
          break;
        }
        case "error":
          setError(String(payload.message || "error"));
          setStreaming(false);
          flush();
          break;
        case "done":
          setStreaming(false);
          flush();
          streamMsgIdRef.current = null;
          setMessages((prev) =>
            applyResearchMeta(prev, {
              selection_case_id: payload.selection_case_id,
              backtest_id: payload.backtest_id,
              backtest_status: payload.backtest_status,
              data_stale: payload.data_stale,
              data_stale_reason: payload.data_stale_reason,
              data_asof_badge: payload.data_asof_badge,
              demo_data: payload.demo_data,
              is_selection: payload.is_selection,
              is_strategy: payload.is_strategy,
            }),
          );
          void refreshSessions();
          break;
        default:
          break;
      }
    },
    [enqueue, flush, refreshSessions, reset],
  );

  const handleEventRef = useRef(handleEvent);
  handleEventRef.current = handleEvent;

  const connect = useCallback(() => {
    if (wsRef.current && wsRef.current.readyState <= 1) return;
    intentionalCloseRef.current = false;
    const ws = new WebSocket(wsUrl());
    wsRef.current = ws;
    ws.onopen = () => {
      setConnected(true);
      setError(null);
      const sid = sessionIdRef.current;
      if (sid) {
        ws.send(JSON.stringify({ type: "subscribe", session_id: sid }));
      }
    };
    ws.onclose = () => {
      setConnected(false);
      if (intentionalCloseRef.current) return;
      if (reconnectTimer.current != null) window.clearTimeout(reconnectTimer.current);
      reconnectTimer.current = window.setTimeout(() => connect(), 1200);
    };
    ws.onerror = () => setConnected(false);
    ws.onmessage = (evt) => {
      try {
        const data = JSON.parse(evt.data as string) as StreamEvent & {
          type: string;
          session?: { messages: ChatMessage[]; id: string };
          active_run?: { events: StreamEvent[]; assistant_buffer: string } | null;
        };
        if (data.type === "snapshot" && data.session) {
          setSessionId(data.session.id);
          setMessages(hydrateResearchMeta(data.session.messages.map(toUi)));
          const active = data.active_run as
            | { status?: string; events?: StreamEvent[]; assistant_buffer?: string }
            | null
            | undefined;
          if (active?.status === "running") {
            setStreaming(true);
          }
          if (active?.events?.length) {
            for (const ev of active.events) handleEventRef.current(ev);
          }
          return;
        }
        if (data.type === "pong") return;
        handleEventRef.current(data);
      } catch {
        /* ignore malformed */
      }
    };
  }, []);

  useEffect(() => {
    void refreshSessions();
    connect();
    return () => {
      intentionalCloseRef.current = true;
      if (reconnectTimer.current != null) {
        window.clearTimeout(reconnectTimer.current);
        reconnectTimer.current = null;
      }
      const ws = wsRef.current;
      wsRef.current = null;
      ws?.close();
    };
    // Mount once: connect/refreshSessions are stable; avoid render-driven reconnect loops.
    // eslint-disable-next-line react-hooks/exhaustive-deps -- intentional empty deps
  }, []);

  const sendChat = useCallback(
    async (
      text: string,
      opts?: {
        regenerate?: boolean;
        demo?: "fabricate_numbers" | "missing_evidence" | null;
        sessionId?: string;
      },
    ) => {
      const trimmed = text.trim();
      if (!trimmed || streaming) return;
      let sid = opts?.sessionId ?? sessionId;
      if (!sid) {
        const created = await createSession();
        sid = created.id;
        setSessionId(sid);
        sessionIdRef.current = sid;
        await refreshSessions();
      } else if (opts?.sessionId) {
        setSessionId(sid);
        sessionIdRef.current = sid;
      }
      if (!opts?.regenerate) {
        setMessages((prev) => [
          ...prev,
          {
            id: `user-${Date.now()}`,
            role: "user",
            content: trimmed,
          },
        ]);
      }
      setStreaming(true);
      if (!wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
        connect();
        await new Promise((r) => setTimeout(r, 400));
      }
      wsRef.current?.send(
        JSON.stringify({
          type: "chat",
          message: trimmed,
          session_id: sid,
          regenerate: Boolean(opts?.regenerate),
          orchestrate: true,
          demo: opts?.demo ?? null,
        }),
      );
    },
    [connect, refreshSessions, sessionId, streaming],
  );

  const abort = useCallback(() => {
    wsRef.current?.send(
      JSON.stringify({ type: "abort", session_id: sessionIdRef.current }),
    );
    setStreaming(false);
    flush();
  }, [flush]);

  const regenerate = useCallback(async () => {
    const lastUser = [...messages].reverse().find((m) => m.role === "user");
    if (!lastUser) return;
    // drop trailing assistant bubble for regen UX
    setMessages((prev) => {
      const copy = [...prev];
      while (copy.length && copy[copy.length - 1].role === "assistant") copy.pop();
      return copy;
    });
    await sendChat(lastUser.content, { regenerate: true });
  }, [messages, sendChat]);

  const selectSession = useCallback(
    async (id: string) => {
      await loadSession(id);
      if (wsRef.current?.readyState === WebSocket.OPEN) {
        wsRef.current.send(JSON.stringify({ type: "subscribe", session_id: id }));
      } else {
        try {
          const snap = await getSnapshot(id);
          if (snap.active_run?.status === "running") {
            setStreaming(true);
          }
          if (snap.active_run?.events) {
            for (const ev of snap.active_run.events) handleEventRef.current(ev);
          }
        } catch {
          /* ignore */
        }
      }
    },
    [loadSession],
  );

  const newChat = useCallback(async () => {
    const created = await createSession();
    setSessionId(created.id);
    sessionIdRef.current = created.id;
    setMessages([]);
    setTrace({ steps: [], tools: [], cards: [] });
    reset();
    await refreshSessions();
    return created.id;
  }, [refreshSessions, reset]);

  const removeSession = useCallback(
    async (id: string) => {
      await deleteSession(id);
      if (sessionId === id) {
        await newChat();
      } else {
        await refreshSessions();
      }
    },
    [newChat, refreshSessions, sessionId],
  );

  const clearTestSessions = useCallback(
    async (titleContains: string) => {
      const res = await bulkDeleteSessions(titleContains);
      const after = await listSessions();
      const activeGone =
        !!sessionId && !after.items.some((s) => s.id === sessionId);
      setSessions(after.items);
      if (activeGone) {
        await newChat();
      }
      return res.deleted;
    },
    [newChat, sessionId],
  );

  return {
    sessions,
    sessionId,
    messages,
    trace,
    streaming,
    connected,
    error,
    query,
    setQuery,
    refreshSessions,
    selectSession,
    newChat,
    removeSession,
    clearTestSessions,
    sendChat,
    abort,
    regenerate,
  };
}
