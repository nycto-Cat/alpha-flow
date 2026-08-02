/**
 * 行情表格 — multi-symbol × trading-day close price heat matrix.
 */
import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from "react";
import { Badge, Button, Card } from "../components/ui";
import { fetchJson } from "../lib/fetchJson";
import { useThemeTokens } from "../styles/tokens";

type StockPick = { code: string; name: string };

type MatrixCell = {
  trade_date: string;
  close: number | null;
  prev_close: number | null;
  change_direction: "up" | "down" | "flat" | "nodata";
};

type MatrixItem = {
  symbol: string;
  name: string;
  rows: MatrixCell[];
};

type MatrixResponse = {
  start: string;
  end: string;
  trade_dates: string[];
  items: MatrixItem[];
  warnings?: string[];
  all_symbols?: boolean;
  symbol_count?: number;
  pagination?: {
    offset: number;
    limit: number;
    total: number;
    has_more: boolean;
  };
};

const ALL_PAGE_SIZE = 50;

type DateMode = "month" | "custom";

function monthBounds(ym: string): { start: string; end: string } {
  const [y, m] = ym.split("-").map(Number);
  const start = `${y}-${String(m).padStart(2, "0")}-01`;
  const last = new Date(y, m, 0).getDate();
  const end = `${y}-${String(m).padStart(2, "0")}-${String(last).padStart(2, "0")}`;
  return { start, end };
}

function currentMonth(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
}

type ThemeTokens = ReturnType<typeof useThemeTokens>["tokens"];

/** Theme-aware tint: semantic color blended into panel background. */
function mixSemantic(color: string, panel: string, pct: number): string {
  return `color-mix(in srgb, ${color} ${pct}%, ${panel})`;
}

function cellStyle(direction: MatrixCell["change_direction"], tokens: ThemeTokens): CSSProperties {
  const panel = tokens.bg.panel;
  switch (direction) {
    case "up":
      return {
        backgroundColor: mixSemantic(tokens.up, panel, 34),
        color: tokens.up,
      };
    case "down":
      return {
        backgroundColor: mixSemantic(tokens.down, panel, 34),
        color: tokens.down,
      };
    case "flat":
      return {
        backgroundColor: mixSemantic(tokens.info, panel, 22),
        color: mixSemantic(tokens.text.muted, tokens.text.primary, 72),
        boxShadow: `inset 0 0 0 1px ${mixSemantic(tokens.info, tokens.border.line, 45)}`,
      };
    default:
      return {
        backgroundColor: mixSemantic(tokens.text.muted, panel, 10),
        color: tokens.text.muted,
      };
  }
}

const LEGEND: { direction: MatrixCell["change_direction"]; label: string }[] = [
  { direction: "up", label: "涨" },
  { direction: "down", label: "跌" },
  { direction: "flat", label: "平" },
  { direction: "nodata", label: "无数据" },
];

function formatCellTooltip(cell: MatrixCell): string {
  if (cell.close == null) {
    return `${cell.trade_date}\n收盘：—（无数据）`;
  }
  const lines = [`${cell.trade_date}`, `收盘：${cell.close.toFixed(2)}`];
  if (cell.prev_close != null) {
    const delta = cell.close - cell.prev_close;
    const pct = cell.prev_close !== 0 ? (delta / cell.prev_close) * 100 : 0;
    const sign = delta >= 0 ? "+" : "";
    lines.push(`较前收：${sign}${delta.toFixed(2)}（${sign}${pct.toFixed(2)}%）`);
  } else {
    lines.push("较前收：—");
  }
  return lines.join("\n");
}

export function CloseMatrixPage() {
  const { tokens } = useThemeTokens();
  const [dateMode, setDateMode] = useState<DateMode>("month");
  const [month, setMonth] = useState(currentMonth());
  const [start, setStart] = useState(() => monthBounds(currentMonth()).start);
  const [end, setEnd] = useState(() => monthBounds(currentMonth()).end);
  const [selected, setSelected] = useState<StockPick[]>([]);
  const [searchQ, setSearchQ] = useState("");
  const [searchHits, setSearchHits] = useState<StockPick[]>([]);
  const [matrix, setMatrix] = useState<MatrixResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [page, setPage] = useState(0);
  const searchTimer = useRef<number | null>(null);

  const effectiveRange = useMemo(() => {
    if (dateMode === "month") return monthBounds(month);
    return { start, end };
  }, [dateMode, month, start, end]);

  useEffect(() => {
    if (!searchQ.trim()) {
      setSearchHits([]);
      return;
    }
    if (searchTimer.current) window.clearTimeout(searchTimer.current);
    searchTimer.current = window.setTimeout(() => {
      void fetchJson<{ items?: StockPick[] }>(
        `/api/market/search-stocks?q=${encodeURIComponent(searchQ.trim())}&limit=10`,
        { retries: 1 },
      )
        .then((data) => setSearchHits(data.items || []))
        .catch(() => setSearchHits([]));
    }, 250);
    return () => {
      if (searchTimer.current) window.clearTimeout(searchTimer.current);
    };
  }, [searchQ]);

  const fetchMatrix = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({
        start: effectiveRange.start,
        end: effectiveRange.end,
      });
      if (selected.length > 0) {
        qs.set("symbols", selected.map((s) => s.code).join(","));
      } else {
        qs.set("offset", String(page * ALL_PAGE_SIZE));
        qs.set("limit", String(ALL_PAGE_SIZE));
      }
      const data = await fetchJson<MatrixResponse>(`/api/market/close-matrix?${qs}`, {
        retries: 1,
        timeoutMs: 45_000,
      });
      setMatrix(data);
    } catch (e) {
      setMatrix(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [selected, effectiveRange, page]);

  useEffect(() => {
    setPage(0);
  }, [effectiveRange.start, effectiveRange.end, selected]);

  useEffect(() => {
    void fetchMatrix();
  }, [fetchMatrix]);

  const rowMap = useMemo(() => {
    const m = new Map<string, Map<string, MatrixCell>>();
    for (const item of matrix?.items || []) {
      const byDate = new Map(item.rows.map((r) => [r.trade_date, r]));
      m.set(item.symbol, byDate);
    }
    return m;
  }, [matrix]);

  const addStock = (pick: StockPick) => {
    if (selected.some((s) => s.code === pick.code)) return;
    if (selected.length >= 20) return;
    setSelected((prev) => [...prev, pick]);
    setSearchQ("");
    setSearchHits([]);
  };

  const removeStock = (code: string) => {
    setSelected((prev) => prev.filter((s) => s.code !== code));
  };

  const clearFilter = () => setSelected([]);

  const showingAll = selected.length === 0;
  const rowCount = matrix?.symbol_count ?? matrix?.items.length ?? 0;
  const pagination = matrix?.pagination;
  const pageCount = pagination ? Math.max(1, Math.ceil(pagination.total / pagination.limit)) : 1;
  const currentPage = pagination ? Math.floor(pagination.offset / pagination.limit) + 1 : 1;

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 p-5">
      <div>
        <h1 className="text-[20px] font-semibold text-ink">行情表格</h1>
        <p className="mt-1 text-[13px] text-muted">
          默认分页展示全部股票（每页 {ALL_PAGE_SIZE} 只）× 交易日收盘价；红涨绿跌。可搜索添加股票缩小范围（最多 20 只）。
        </p>
        <div className="mt-2 flex flex-wrap items-center gap-3 text-[12px] text-muted">
          {LEGEND.map(({ direction, label }) => (
            <span key={direction} className="inline-flex items-center gap-1.5">
              <span
                className="inline-block h-3.5 w-7 rounded-sm border border-line/40 font-num text-[10px] leading-[14px]"
                style={cellStyle(direction, tokens)}
                aria-hidden
              />
              {label}
            </span>
          ))}
        </div>
      </div>

      <Card className="space-y-3 p-4">
        <div className="flex flex-wrap items-end gap-3">
          <div className="relative min-w-[200px] flex-1">
            <label className="text-[12px] text-muted">
              搜索股票（代码/名称）
              <input
                type="text"
                value={searchQ}
                onChange={(e) => setSearchQ(e.target.value)}
                placeholder="600519 或 茅台"
                className="mt-1 w-full rounded border border-line bg-elevated px-2 py-1.5 text-[13px] text-ink"
              />
            </label>
            {searchHits.length > 0 ? (
              <ul className="absolute z-20 mt-1 max-h-48 w-full overflow-auto rounded border border-line bg-panel shadow-lg">
                {searchHits.map((h) => (
                  <li key={h.code}>
                    <button
                      type="button"
                      className="block w-full px-3 py-2 text-left text-[13px] hover:bg-elevated"
                      onClick={() => addStock(h)}
                    >
                      <span className="font-num text-ink">{h.code}</span>
                      <span className="ml-2 text-muted">{h.name}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </div>

          <div className="flex items-center gap-2 text-[12px] text-muted">
            <label className="flex items-center gap-1">
              <input
                type="radio"
                checked={dateMode === "month"}
                onChange={() => setDateMode("month")}
              />
              按月
            </label>
            <label className="flex items-center gap-1">
              <input
                type="radio"
                checked={dateMode === "custom"}
                onChange={() => setDateMode("custom")}
              />
              自定义
            </label>
          </div>

          {dateMode === "month" ? (
            <label className="text-[12px] text-muted">
              月份
              <input
                type="month"
                value={month}
                onChange={(e) => setMonth(e.target.value)}
                className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
              />
            </label>
          ) : (
            <>
              <label className="text-[12px] text-muted">
                起始
                <input
                  type="date"
                  value={start}
                  onChange={(e) => setStart(e.target.value)}
                  className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
                />
              </label>
              <label className="text-[12px] text-muted">
                结束
                <input
                  type="date"
                  value={end}
                  onChange={(e) => setEnd(e.target.value)}
                  className="ml-1 rounded border border-line bg-elevated px-2 py-1 text-ink"
                />
              </label>
            </>
          )}

          <Button size="sm" disabled={loading} onClick={() => void fetchMatrix()}>
            {loading ? "加载中…" : "刷新矩阵"}
          </Button>
          {!showingAll ? (
            <Button size="sm" variant="ghost" disabled={loading} onClick={clearFilter}>
              显示全部
            </Button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {showingAll ? (
            <Badge tone="info">
              全部股票{rowCount > 0 ? `（共 ${rowCount} 只）` : ""}
              {pagination ? ` · 第 ${currentPage}/${pageCount} 页` : ""}
            </Badge>
          ) : (
            selected.map((s) => (
              <Badge key={s.code} tone="neutral">
                <span className="font-num">{s.code}</span>
                <span className="ml-1">{s.name}</span>
                <button
                  type="button"
                  className="ml-2 text-muted hover:text-ink"
                  aria-label={`移除 ${s.code}`}
                  onClick={() => removeStock(s.code)}
                >
                  ×
                </button>
              </Badge>
            ))
          )}
        </div>
      </Card>

      {showingAll && pagination && pageCount > 1 ? (
        <div className="flex flex-wrap items-center gap-2 text-[13px]">
          <Button size="sm" variant="ghost" disabled={loading || page <= 0} onClick={() => setPage((p) => p - 1)}>
            上一页
          </Button>
          <span className="text-muted">
            {pagination.offset + 1}–{pagination.offset + matrix!.items.length} / {pagination.total}
          </span>
          <Button
            size="sm"
            variant="ghost"
            disabled={loading || !pagination.has_more}
            onClick={() => setPage((p) => p + 1)}
          >
            下一页
          </Button>
        </div>
      ) : null}

      {error ? (
        <p className="rounded border border-down/40 bg-down/10 px-3 py-2 text-[13px] text-down">{error}</p>
      ) : null}

      {matrix?.warnings?.length ? (
        <p className="text-[12px] text-warn">{matrix.warnings.join("；")}</p>
      ) : null}

      {!loading && !matrix && !error ? (
        <p className="text-[13px] text-muted">正在加载矩阵…</p>
      ) : null}

      {matrix && matrix.trade_dates.length > 0 ? (
        <div className="min-h-0 flex-1 overflow-auto rounded-[8px] border border-line bg-panel">
          <table className="min-w-full border-collapse text-[12px]">
            <thead>
              <tr>
                <th className="sticky left-0 top-0 z-30 min-w-[140px] border-b border-r border-line bg-panel px-3 py-2 text-left text-muted">
                  股票
                </th>
                {matrix.trade_dates.map((d) => (
                  <th
                    key={d}
                    className="sticky top-0 z-20 min-w-[72px] border-b border-line bg-panel px-2 py-2 text-center font-num text-muted"
                  >
                    {d.slice(5)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {matrix.items.map((item) => (
                <tr key={item.symbol} className="border-b border-line/60">
                  <td className="sticky left-0 z-10 border-r border-line bg-panel px-3 py-2">
                    <div className="font-num text-ink">{item.symbol}</div>
                    <div className="text-[11px] text-muted">{item.name}</div>
                  </td>
                  {matrix.trade_dates.map((d) => {
                    const cell = rowMap.get(item.symbol)?.get(d) || {
                      trade_date: d,
                      close: null,
                      prev_close: null,
                      change_direction: "nodata" as const,
                    };
                    return (
                      <td
                        key={d}
                        title={formatCellTooltip(cell)}
                        className="px-2 py-2 text-center font-num"
                        style={cellStyle(cell.change_direction, tokens)}
                      >
                        {cell.close != null ? cell.close.toFixed(2) : "—"}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}

      {!loading && matrix && matrix.trade_dates.length === 0 ? (
        <p className="text-[13px] text-muted">所选区间无交易日</p>
      ) : null}
    </div>
  );
}
