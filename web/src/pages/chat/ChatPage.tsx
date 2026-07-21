import { useEffect, useState } from "react";
import { useSessionChat } from "../../hooks/useSessionChat";
import { MessagePane, TracePane } from "./MessagePane";
import { SessionList } from "./SessionList";

export function ChatPage() {
  const chat = useSessionChat();
  const [traceOpen, setTraceOpen] = useState(true);

  useEffect(() => {
    const t = window.setTimeout(() => {
      void chat.refreshSessions(chat.query || undefined);
    }, 250);
    return () => window.clearTimeout(t);
  }, [chat.query]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="flex h-full min-h-0">
      <SessionList
        sessions={chat.sessions}
        activeId={chat.sessionId}
        query={chat.query}
        onQuery={chat.setQuery}
        onSelect={(id) => void chat.selectSession(id)}
        onNew={() => void chat.newChat()}
      />
      <MessagePane
        messages={chat.messages}
        streaming={chat.streaming}
        connected={chat.connected}
        error={chat.error}
        onSend={(text) => void chat.sendChat(text)}
        onAbort={chat.abort}
        onRegenerate={() => void chat.regenerate()}
      />
      <TracePane
        open={traceOpen}
        onToggle={() => setTraceOpen((v) => !v)}
        trace={chat.trace}
      />
    </div>
  );
}
