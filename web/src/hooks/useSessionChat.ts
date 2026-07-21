import { useCallback, useEffect, useRef, useState } from "react";
import {
  createSession,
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
  steps: Array<{ id: number; title: string; tool?: string | null; done?: boolean }>;
  tools: Array<{ name: string; status: string; summary?: string; arguments?: unknown }>;
  risk?: { decision: string; reason?: string };
};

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
  const [trace, setTrace] = useState<TraceState>({ steps: [], tools: [] });
  const [streaming, setStreaming] = useState(false);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const wsRef = useRef<WebSocket | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const streamMsgIdRef = useRef<string | null>(null);
  const reconnectTimer = useRef<number | null>(null);
  const typewriter = useTypewriter(3);

  useEffect(() => {
    sessionIdRef.current = sessionId;
  }, [sessionId]);

  // Mirror typewriter into the streaming assistant bubble
  useEffect(() => {
    const id = streamMsgIdRef.current;
    if (!id) return;
    setMessages((prev) =>
      prev.map((m) => (m.id === id ? { ...m, content: typewriter.displayed } : m)),
    );
  }, [typewriter.displayed]);

  const refreshSessions = useCallback(async (q?: string) => {
    const res = await listSessions(q);
    setSessions(res.items);
  }, []);

  const loadSession = useCallback(async (id: string) => {
    const detail = await getSession(id);
    setSessionId(id);
    setMessages(detail.messages.map(toUi));
    setTrace({ steps: [], tools: [] });
    typewriter.reset();
    streamMsgIdRef.current = null;
    // Rebuild light trace from stored events
    const steps: TraceState["steps"] = [];
    const tools: TraceState["tools"] = [];
    for (const m of detail.messages) {
      if (m.event_type === "plan") {
        const raw = (m.payload?.steps as TraceState["steps"]) || [];
        steps.push(...raw.map((s) => ({ ...s, done: true })));
      }
      if (m.event_type === "tool_call") {
        tools.push({
          name: String(m.payload?.name || ""),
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
    }
    setTrace({ steps, tools });
  }, [typewriter]);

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
          setTrace({ steps: [], tools: [] });
          typewriter.reset();
          streamMsgIdRef.current = `stream-${Date.now()}`;
          setMessages((prev) => [
            ...prev,
            {
              id: streamMsgIdRef.current!,
              role: "assistant",
              content: "",
              agent_role: String(payload.role || "agent"),
              streaming: true,
            },
          ]);
          break;
        case "plan": {
          const steps = (payload.steps as TraceState["steps"]) || [];
          setTrace((t) => ({ ...t, steps: steps.map((s) => ({ ...s, done: false })) }));
          break;
        }
        case "token": {
          const phase = String(payload.phase || "answer");
          if (phase === "answer" || phase === "stage_conclusion") {
            typewriter.enqueue(String(payload.text || ""));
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
                status: "running",
                arguments: payload.arguments,
              },
            ],
            steps: t.steps.map((s, i) =>
              s.tool === payload.name && !s.done
                ? { ...s, done: true }
                : i === t.steps.findIndex((x) => !x.done)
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
          break;
        case "risk_gate":
          setTrace((t) => ({
            ...t,
            risk: {
              decision: String(payload.decision || ""),
              reason: String(payload.reason || ""),
            },
          }));
          break;
        case "error":
          setError(String(payload.message || "error"));
          setStreaming(false);
          typewriter.flush();
          break;
        case "done":
          setStreaming(false);
          typewriter.flush();
          streamMsgIdRef.current = null;
          void refreshSessions();
          break;
        default:
          break;
      }
    },
    [refreshSessions, typewriter],
  );

  const connect = useCallback(() => {
    if (wsRef.current && wsRef.current.readyState <= 1) return;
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
          setMessages(data.session.messages.map(toUi));
          if (data.active_run?.events?.length) {
            for (const ev of data.active_run.events) handleEvent(ev);
          }
          return;
        }
        if (data.type === "pong") return;
        handleEvent(data);
      } catch {
        /* ignore malformed */
      }
    };
  }, [handleEvent]);

  useEffect(() => {
    void refreshSessions();
    connect();
    return () => {
      if (reconnectTimer.current != null) window.clearTimeout(reconnectTimer.current);
      wsRef.current?.close();
    };
  }, [connect, refreshSessions]);

  const sendChat = useCallback(
    async (text: string, opts?: { regenerate?: boolean }) => {
      const trimmed = text.trim();
      if (!trimmed || streaming) return;
      let sid = sessionId;
      if (!sid) {
        const created = await createSession();
        sid = created.id;
        setSessionId(sid);
        await refreshSessions();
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
        // wait briefly for open
        await new Promise((r) => setTimeout(r, 400));
      }
      wsRef.current?.send(
        JSON.stringify({
          type: "chat",
          message: trimmed,
          session_id: sid,
          regenerate: Boolean(opts?.regenerate),
        }),
      );
    },
    [connect, refreshSessions, sessionId, streaming],
  );

  const abort = useCallback(() => {
    wsRef.current?.send(JSON.stringify({ type: "abort" }));
    setStreaming(false);
    typewriter.flush();
  }, [typewriter]);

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
          if (snap.active_run?.events) {
            for (const ev of snap.active_run.events) handleEvent(ev);
          }
        } catch {
          /* ignore */
        }
      }
    },
    [handleEvent, loadSession],
  );

  const newChat = useCallback(async () => {
    const created = await createSession();
    setSessionId(created.id);
    setMessages([]);
    setTrace({ steps: [], tools: [] });
    typewriter.reset();
    await refreshSessions();
  }, [refreshSessions, typewriter]);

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
    sendChat,
    abort,
    regenerate,
  };
}
