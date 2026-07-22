import { Badge, Button, Card } from "../../components/ui";
import type { SessionBrief } from "../../lib/api";

export function SessionList({
  sessions,
  activeId,
  query,
  onQuery,
  onSelect,
  onNew,
  onDelete,
  onBulkClear,
  bulkBusy,
}: {
  sessions: SessionBrief[];
  activeId: string | null;
  query: string;
  onQuery: (q: string) => void;
  onSelect: (id: string) => void;
  onNew: () => void;
  onDelete: (id: string) => void;
  onBulkClear: (titleContains: string) => void;
  bulkBusy?: boolean;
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
      <div className="border-b border-line px-3 py-2">
        <Button
          variant="secondary"
          size="sm"
          className="w-full"
          disabled={bulkBusy}
          onClick={() => {
            const kw = window.prompt(
              "清空标题包含关键词的测试会话（如「测试」「test」）",
              "测试",
            );
            if (!kw?.trim()) return;
            if (
              !window.confirm(
                `确定批量删除标题包含「${kw.trim()}」的会话？此操作将归档匹配会话。`,
              )
            ) {
              return;
            }
            onBulkClear(kw.trim());
          }}
        >
          {bulkBusy ? "清空中…" : "清空测试会话"}
        </Button>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-2">
        {sessions.length === 0 ? (
          <p className="px-2 py-6 text-center text-[12px] text-muted">暂无会话</p>
        ) : (
          sessions.map((s) => {
            const active = s.id === activeId;
            return (
              <div
                key={s.id}
                className={[
                  "group relative mb-1 w-full rounded-[8px] border transition-colors duration-150",
                  active
                    ? "border-accent-dim bg-elevated"
                    : "border-transparent hover:border-line hover:bg-elevated/50",
                ].join(" ")}
              >
                <button
                  type="button"
                  onClick={() => onSelect(s.id)}
                  className="w-full px-3 py-2 pr-9 text-left"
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
                <button
                  type="button"
                  title="删除会话"
                  aria-label={`删除会话 ${s.title}`}
                  className="absolute right-2 top-2 hidden rounded-[4px] p-1 text-muted opacity-0 transition-opacity hover:bg-base hover:text-up group-hover:inline-flex group-hover:opacity-100"
                  onClick={(e) => {
                    e.stopPropagation();
                    if (!window.confirm(`确定删除会话「${s.title}」？`)) return;
                    onDelete(s.id);
                  }}
                >
                  <TrashIcon />
                </button>
              </div>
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

function TrashIcon() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden>
      <path
        d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
      <path
        d="M10 11v6M14 11v6"
        stroke="currentColor"
        strokeWidth="1.6"
        strokeLinecap="round"
      />
    </svg>
  );
}
