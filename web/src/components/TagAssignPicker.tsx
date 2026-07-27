import { useEffect, useMemo, useRef, useState } from "react";
import { Button } from "./ui/Button";

export type TagPickOption = {
  id: string;
  name: string;
  color?: string | null;
  member_count?: number;
};

export type TagPickerMode = "assign" | "remove";

/**
 * Assign: pick existing tag or confirm-create when no match.
 * Remove: pick existing tag only (search/select).
 */
export function TagAssignPicker({
  open,
  tags,
  mode = "assign",
  title,
  subtitle,
  busy = false,
  onClose,
  onAssign,
}: {
  open: boolean;
  tags: TagPickOption[];
  mode?: TagPickerMode;
  title?: string;
  subtitle?: string;
  busy?: boolean;
  onClose: () => void;
  /** Assign or remove by tag name (mode decides). */
  onAssign: (tagName: string) => void | Promise<void>;
}) {
  const isRemove = mode === "remove";
  const resolvedTitle = title ?? (isRemove ? "移除标签" : "添加标签");
  const [query, setQuery] = useState("");
  const [confirmCreate, setConfirmCreate] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (!open) return;
    setQuery("");
    setConfirmCreate(false);
    const t = window.setTimeout(() => inputRef.current?.focus(), 30);
    return () => window.clearTimeout(t);
  }, [open, mode]);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  const q = query.trim();
  const filtered = useMemo(() => {
    if (!q) return tags;
    const lower = q.toLowerCase();
    return tags.filter((t) => t.name.toLowerCase().includes(lower));
  }, [tags, q]);

  const exact = useMemo(
    () => tags.find((t) => t.name.toLowerCase() === q.toLowerCase()) || null,
    [tags, q],
  );

  const noMatch = q.length > 0 && filtered.length === 0;

  useEffect(() => {
    if (!noMatch) setConfirmCreate(false);
  }, [noMatch]);

  if (!open) return null;

  const pick = (name: string) => {
    if (busy || !name.trim()) return;
    void onAssign(name.trim());
  };

  const onSubmit = () => {
    if (busy || !q) return;
    if (exact) {
      pick(exact.name);
      return;
    }
    if (filtered.length === 1) {
      pick(filtered[0].name);
      return;
    }
    if (filtered.length > 1) return;
    if (isRemove) return;
    if (confirmCreate || tags.length === 0) {
      pick(q);
      return;
    }
    setConfirmCreate(true);
  };

  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-[12vh]">
      <button
        type="button"
        aria-label="关闭"
        className="absolute inset-0 bg-base/70"
        onClick={onClose}
        disabled={busy}
      />
      <div
        role="dialog"
        aria-modal="true"
        aria-label={resolvedTitle}
        className="relative z-10 w-full max-w-sm overflow-hidden rounded-[10px] border border-line bg-panel shadow-xl"
      >
        <div className="border-b border-line px-4 py-3">
          <h2 className="text-[14px] font-semibold text-ink">{resolvedTitle}</h2>
          {subtitle ? <p className="mt-0.5 text-[12px] text-muted">{subtitle}</p> : null}
        </div>

        <div className="space-y-2 p-3">
          <input
            ref={inputRef}
            type="text"
            value={query}
            disabled={busy}
            placeholder={
              isRemove
                ? tags.length
                  ? "搜索要移除的标签"
                  : "暂无可移除标签"
                : tags.length
                  ? "搜索标签，或输入名称"
                  : "输入新标签名称"
            }
            className="w-full rounded-[8px] border border-line bg-base px-3 py-2 text-[13px] text-ink outline-none focus:border-accent"
            onChange={(e) => {
              setQuery(e.target.value);
              setConfirmCreate(false);
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                e.preventDefault();
                onSubmit();
              }
            }}
          />

          {tags.length > 0 && !(noMatch && !isRemove) ? (
            <ul className="max-h-52 overflow-auto rounded-[8px] border border-line">
              {filtered.length === 0 ? (
                <li className="px-3 py-2 text-[12px] text-muted">
                  {isRemove ? "未找到该标签" : "无匹配标签"}
                </li>
              ) : (
                filtered.map((t) => (
                  <li key={t.id || t.name}>
                    <button
                      type="button"
                      disabled={busy}
                      className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-ink hover:bg-elevated disabled:opacity-50"
                      onClick={() => pick(t.name)}
                    >
                      <span
                        className="h-2.5 w-2.5 shrink-0 rounded-full"
                        style={{ backgroundColor: t.color || "var(--accent, #5B8DEF)" }}
                      />
                      <span className="min-w-0 flex-1 truncate">{t.name}</span>
                      {t.member_count != null ? (
                        <span className="shrink-0 text-[11px] text-muted">{t.member_count}</span>
                      ) : null}
                    </button>
                  </li>
                ))
              )}
            </ul>
          ) : null}

          {!isRemove && tags.length === 0 && !q ? (
            <p className="px-1 text-[12px] text-muted">暂无标签，输入名称后回车新增</p>
          ) : null}

          {isRemove && tags.length === 0 ? (
            <p className="px-1 text-[12px] text-muted">当前没有可选标签</p>
          ) : null}

          {!isRemove && (noMatch || (tags.length === 0 && q)) ? (
            <div className="rounded-[8px] border border-dashed border-line bg-elevated px-3 py-2.5">
              {confirmCreate || tags.length === 0 ? (
                <div className="space-y-2">
                  <p className="text-[12px] text-muted">
                    没有「<span className="font-medium text-ink">{q}</span>」标签，确认新增并打标？
                  </p>
                  <div className="flex justify-end gap-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      disabled={busy}
                      onClick={() => setConfirmCreate(false)}
                    >
                      取消
                    </Button>
                    <Button size="sm" disabled={busy} onClick={() => pick(q)}>
                      新增并打标
                    </Button>
                  </div>
                </div>
              ) : (
                <div className="flex items-center justify-between gap-2">
                  <p className="text-[12px] text-muted">
                    未找到「<span className="text-ink">{q}</span>」
                  </p>
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busy}
                    onClick={() => setConfirmCreate(true)}
                  >
                    新增标签
                  </Button>
                </div>
              )}
            </div>
          ) : null}

          {isRemove && noMatch ? (
            <p className="px-1 text-[12px] text-muted">
              没有「{q}」标签，无法移除
            </p>
          ) : null}

          {q && filtered.length > 1 && !exact ? (
            <p className="px-1 text-[11px] text-muted">有多条匹配，请点击选择</p>
          ) : null}
        </div>

        <div className="flex justify-end gap-2 border-t border-line px-3 py-2.5">
          <Button size="sm" variant="ghost" disabled={busy} onClick={onClose}>
            关闭
          </Button>
          {exact ? (
            <Button size="sm" disabled={busy} onClick={() => pick(exact.name)}>
              {isRemove ? `移除「${exact.name}」` : `打上「${exact.name}」`}
            </Button>
          ) : !isRemove && q && noMatch ? (
            <Button
              size="sm"
              disabled={busy}
              onClick={() => (confirmCreate ? pick(q) : setConfirmCreate(true))}
            >
              {confirmCreate ? "确认新增" : "继续"}
            </Button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
