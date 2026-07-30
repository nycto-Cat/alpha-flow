/**
 * 行情图块 — multi-symbol × trading-day close price heat matrix.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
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
};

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

function cellBg(direction: MatrixCell["change_direction"], tokens: ReturnType<typeof useThemeTokens>["tokens"]) {
  switch (direction) {
    case "up":
      return `${tokens.up}22`;
    case "down":
      return `${tokens.down}22`;
    case "flat":
      return tokens.bg.elevated;
    default:
      return tokens.bg.panel;
  }
}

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
  const [defaultNote, setDefaultNote] = useState<string | null>(null);
  const searchTimer = useRef<number | null>(null);
  const initDone = useRef(false);

  const effectiveRange = useMemo(() => {
    if (dateMode === "month") return monthBounds(month);
    return { start, end };
  }, [dateMode, month, start, end]);

  const loadDefaults = useCallback(async () => {
    try {
      const pos = await fetchJson<{ items?: { symbol: string; name?: string }[] }>(
        `/api/paper/positions?account_id=paper_user`,
        { retries: 1 },
      );
      const fromPos = (pos.items || [])
        .filter((p) => p.symbol)
        .slice(0, 10)
        .map((p) => ({ code: p.symbol, name: p.name || p.symbol }));
      if (fromPos.length > 0) {
        setSelected(fromPos.slice(0, 20));
        setDefaultNote(null);
        return;
      }
      const stocks = await fetchJson<{ items?: { symbol: string; name: string }[] }>(
        "/api/stocks?size=5&sort=symbol&order=asc",
        { retries: 1 },
      );
      const picks = (stocks.items || []).slice(0, 5).map((s) => ({
        code: s.symbol,
        name: s.name || s.symbol,
      }));
      if (picks.length > 0) {
        setSelected(picks);
        setDefaultNote("默认示例（沪深成分样例），请自选股票比对");
      }
    } catch {
      setDefaultNote("未能加载默认股票，请手动搜索添加");
    }
  }, []);

  useEffect(() => {
    if (initDone.current) return;
    initDone.current = true;
    void loadDefaults();
  }, [loadDefaults]);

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
    if (selected.length === 0) {
      setMatrix(null);
      setError("请至少选择 1 只股票");
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams({
        symbols: selected.map((s) => s.code).join(","),
        start: effectiveRange.start,
        end: effectiveRange.end,
      });
      const data = await fetchJson<MatrixResponse>(`/api/market/close-matrix?${qs}`, { retries: 1 });
      setMatrix(data);
    } catch (e) {
      setMatrix(null);
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [selected, effectiveRange]);

  useEffect(() => {
    if (selected.length === 0) return;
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

  return (
    <div className="flex min-h-0 flex-1 flex-col gap-4 p-5">
      <div>
        <h1 className="text-[20px] font-semibold text-ink">行情图块</h1>
        <p className="mt-1 text-[13px] text-muted">
          多股 × 交易日收盘价矩阵；红涨绿跌（相对前一交易日收盘）。只读展示，数据来自 stock_daily。
        </p>
      </div>

      {defaultNote ? (
        <p className="rounded border border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn">
          {defaultNote}
        </p>
      ) : null}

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

          <Button size="sm" disabled={loading || selected.length === 0} onClick={() => void fetchMatrix()}>
            {loading ? "加载中…" : "刷新矩阵"}
          </Button>
        </div>

        <div className="flex flex-wrap gap-2">
          {selected.map((s) => (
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
          ))}
          {selected.length === 0 ? (
            <span className="text-[12px] text-muted">未选择股票</span>
          ) : null}
        </div>
      </Card>

      {error ? (
        <p className="rounded border border-down/40 bg-down/10 px-3 py-2 text-[13px] text-down">{error}</p>
      ) : null}

      {matrix?.warnings?.length ? (
        <p className="text-[12px] text-warn">{matrix.warnings.join("；")}</p>
      ) : null}

      {!loading && !matrix && !error && selected.length > 0 ? (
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
                        className="px-2 py-2 text-center font-num text-ink"
                        style={{ backgroundColor: cellBg(cell.change_direction, tokens) }}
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
