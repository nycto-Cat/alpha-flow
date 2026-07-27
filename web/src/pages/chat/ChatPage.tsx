import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useSessionChat } from "../../hooks/useSessionChat";
import { EvidenceCaseDrawer, MessagePane, TracePane } from "./MessagePane";
import { SessionList } from "./SessionList";

export function ChatPage() {
  const chat = useSessionChat();
  const [traceOpen, setTraceOpen] = useState(true);
  const [evidenceCaseId, setEvidenceCaseId] = useState<string | null>(null);
  const [bulkBusy, setBulkBusy] = useState(false);
  const [params, setParams] = useSearchParams();
  const prefired = useRef(false);

  useEffect(() => {
    const t = window.setTimeout(() => {
      void chat.refreshSessions(chat.query || undefined);
    }, 250);
    return () => window.clearTimeout(t);
  }, [chat.query]); // eslint-disable-line react-hooks/exhaustive-deps

  // Prefill from /chat?q=... (行情中心 Agent 选股 / 行点击)
  useEffect(() => {
    const q = params.get("q") || params.get("message");
    if (!q || prefired.current || chat.streaming) return;
    if (!chat.connected) return;
    prefired.current = true;
    void (async () => {
      const sid = await chat.newChat();
      await chat.sendChat(q, { sessionId: sid });
      setParams({}, { replace: true });
    })();
  }, [params, chat.connected, chat.streaming]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <div className="flex h-full min-h-0">
      <SessionList
        sessions={chat.sessions}
        activeId={chat.sessionId}
        query={chat.query}
        onQuery={chat.setQuery}
        onSelect={(id) => void chat.selectSession(id)}
        onNew={() => void chat.newChat()}
        onDelete={(id) => void chat.removeSession(id)}
        bulkBusy={bulkBusy}
        onBulkClear={(kw) => {
          setBulkBusy(true);
          void chat
            .clearTestSessions(kw)
            .then((n) => {
              window.alert(`已清空 ${n} 条匹配会话`);
            })
            .catch((e: Error) => window.alert(e.message))
            .finally(() => setBulkBusy(false));
        }}
      />
      <MessagePane
        messages={chat.messages}
        streaming={chat.streaming}
        connected={chat.connected}
        error={chat.error}
        onSend={(text) => void chat.sendChat(text)}
        onAbort={chat.abort}
        onRegenerate={() => void chat.regenerate()}
        onOpenEvidence={(caseId) => setEvidenceCaseId(caseId)}
      />
      <TracePane
        open={traceOpen}
        onToggle={() => setTraceOpen((v) => !v)}
        trace={chat.trace}
      />
      <EvidenceCaseDrawer
        caseId={evidenceCaseId}
        onClose={() => setEvidenceCaseId(null)}
      />
    </div>
  );
}
