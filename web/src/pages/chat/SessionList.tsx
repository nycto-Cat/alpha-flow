import { Badge, Button, Card } from "../../components/ui";
import type { SessionBrief } from "../../lib/api";

export function SessionList({
  sessions,
  activeId,
  query,
  onQuery,
  onSelect,
  onNew,
}: {
  sessions: SessionBrief[];
  activeId: string | null;
  query: string;
  onQuery: (q: string) => void;
  onSelect: (id: string) => void;
  onNew: () => void;
}) {
  return (
    <aside className="flex w-[280px] shrink-0 flex-col border-r border-line bg-panel">
      <div className="flex items-center gap-2 border-b border-line p-3">
        <input
          value={query}
          onChange={(e) => onQuery(e.target.value)}
          placeholder="搜索会话…"
          className="min-w-0 flex-1 rounded-[8px] border border-line bg-elevated px-2.5 py-1.5 text-[13px] text-ink outline-none placeholder:text-muted focus:border-accent-dim"
        />
        <Button size="sm" onClick={onNew}>
          新建
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2">
        {sessions.length === 0 ? (
          <p className="px-2 py-6 text-center text-[12px] text-muted">暂无会话</p>
        ) : (
          sessions.map((s) => {
            const active = s.id === activeId;
            return (
              <button
                key={s.id}
                type="button"
                onClick={() => onSelect(s.id)}
                className={[
                  "mb-1 w-full rounded-[8px] border px-3 py-2 text-left transition-colors duration-150",
                  active
                    ? "border-accent-dim bg-elevated"
                    : "border-transparent hover:border-line hover:bg-elevated/50",
                ].join(" ")}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate text-[13px] font-medium text-ink">{s.title}</span>
                  {active ? <Badge tone="accent">当前</Badge> : null}
                </div>
                {s.summary ? (
                  <p className="mt-1 line-clamp-2 text-[11px] text-muted">{s.summary}</p>
                ) : (
                  <p className="mt-1 text-[11px] text-muted">尚无摘要</p>
                )}
              </button>
            );
          })
        )}
      </div>
      <Card className="m-2 hover:border-line">
        <p className="px-3 py-2 text-[11px] text-muted">历史持久化于 PostgreSQL，刷新可继续。</p>
      </Card>
    </aside>
  );
}
