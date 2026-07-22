export type SessionBrief = {
  id: string;
  title: string;
  summary: string | null;
  status: string;
  created_at: string | null;
  updated_at: string | null;
  meta?: Record<string, unknown>;
};

export type ChatMessage = {
  id: string;
  session_id: string;
  seq: number;
  role: string;
  agent_role: string | null;
  content: string;
  event_type: string | null;
  payload: Record<string, unknown>;
  created_at: string | null;
};

export type SessionDetail = SessionBrief & {
  messages: ChatMessage[];
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(init?.headers || {}) },
    ...init,
  });
  if (!res.ok) {
    const text = await res.text();
    throw new Error(`${res.status} ${text}`);
  }
  return res.json() as Promise<T>;
}

export function listSessions(q?: string) {
  const qs = q ? `?q=${encodeURIComponent(q)}` : "";
  return request<{ items: SessionBrief[]; count: number }>(`/api/sessions${qs}`);
}

export function createSession(title?: string) {
  return request<SessionBrief>("/api/sessions", {
    method: "POST",
    body: JSON.stringify({ title: title || "新会话" }),
  });
}

export function getSession(id: string) {
  return request<SessionDetail>(`/api/sessions/${id}`);
}

export function getSnapshot(id: string) {
  return request<{
    session: SessionDetail;
    active_run: {
      status: string;
      events: StreamEvent[];
      assistant_buffer: string;
    } | null;
  }>(`/api/sessions/${id}/snapshot`);
}

export function deleteSession(id: string) {
  return request<{ ok: boolean }>(`/api/sessions/${id}`, { method: "DELETE" });
}

export function bulkDeleteSessions(titleContains: string) {
  return request<{ ok: boolean; deleted: number }>("/api/sessions/bulk_delete", {
    method: "POST",
    body: JSON.stringify({ title_contains: titleContains }),
  });
}

export type StreamEvent = {
  type: string;
  ts?: string;
  session_id?: string | null;
  payload?: Record<string, unknown>;
};

export function wsUrl(path = "/ws/session"): string {
  const proto = window.location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${window.location.host}${path}`;
}
