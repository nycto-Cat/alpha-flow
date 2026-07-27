import { useEffect, useMemo, useState } from "react";
import { Button } from "./ui/Button";

const PAGE_SIZE_KEY = "alphaflow.pageSize";
const PAGE_SIZES = [10, 20, 50, 100] as const;

export function readStoredPageSize(defaultSize = 20): number {
  try {
    const raw = localStorage.getItem(PAGE_SIZE_KEY);
    const n = raw ? Number(raw) : defaultSize;
    if (PAGE_SIZES.includes(n as (typeof PAGE_SIZES)[number])) return n;
  } catch {
    /* ignore */
  }
  return defaultSize;
}

export function writeStoredPageSize(size: number): void {
  try {
    localStorage.setItem(PAGE_SIZE_KEY, String(size));
  } catch {
    /* ignore */
  }
}

/**
 * Shared list pagination: page size 10/20/50/100 (remembered), jump, totals.
 */
export function Pagination({
  total,
  page,
  pageSize,
  onPageChange,
  onPageSizeChange,
  disabled = false,
}: {
  total: number;
  page: number;
  pageSize: number;
  onPageChange: (page: number) => void;
  onPageSizeChange?: (size: number) => void;
  disabled?: boolean;
}) {
  const pages = Math.max(1, Math.ceil(Math.max(0, total) / Math.max(1, pageSize)));
  const safePage = Math.min(Math.max(1, page), pages);
  const [jump, setJump] = useState(String(safePage));

  useEffect(() => {
    setJump(String(safePage));
  }, [safePage]);

  const range = useMemo(() => {
    if (total <= 0) return { from: 0, to: 0 };
    const from = (safePage - 1) * pageSize + 1;
    const to = Math.min(total, safePage * pageSize);
    return { from, to };
  }, [total, safePage, pageSize]);

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 py-2 text-[12px] text-muted">
      <span>
        共 {total} 条
        {total > 0 ? ` · ${range.from}-${range.to}` : ""} · 第 {safePage}/{pages} 页
      </span>
      <div className="flex flex-wrap items-center gap-2">
        {onPageSizeChange ? (
          <label className="flex items-center gap-1">
            每页
            <select
              className="rounded border border-line bg-base px-1.5 py-1 text-[12px] text-ink"
              value={pageSize}
              disabled={disabled}
              onChange={(e) => {
                const n = Number(e.target.value);
                writeStoredPageSize(n);
                onPageSizeChange(n);
              }}
            >
              {PAGE_SIZES.map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </label>
        ) : null}
        <Button
          size="sm"
          variant="secondary"
          disabled={disabled || safePage <= 1}
          onClick={() => onPageChange(safePage - 1)}
        >
          上一页
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={disabled || safePage >= pages}
          onClick={() => onPageChange(safePage + 1)}
        >
          下一页
        </Button>
        <label className="flex items-center gap-1">
          跳转
          <input
            type="number"
            min={1}
            max={pages}
            className="w-14 rounded border border-line bg-base px-1.5 py-1 font-num text-[12px] text-ink"
            value={jump}
            disabled={disabled}
            onChange={(e) => setJump(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter") return;
              const n = Math.min(pages, Math.max(1, Number(jump) || 1));
              onPageChange(n);
            }}
          />
        </label>
      </div>
    </div>
  );
}
