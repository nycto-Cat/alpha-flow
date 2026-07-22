import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Badge,
  Button,
  DemoDataBanner,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "../components/ui";
import { formatDataAsOf } from "../lib/dataAsOf";

type StockRow = {
  symbol: string;
  name: string;
  latest: number | null;
  change_pct: number | null;
  volume: number | null;
  turnover: number | null;
  turnover_rate: number | null;
  pe: number | null;
  pb: number | null;
  total_market_cap: number | null;
  total_market_cap_yi: number | null;
  industry: string;
  snapshot_time: string | null;
  source: string;
};

type Chip = {
  id: string;
  label: string;
  apply: Record<string, number | string>;
};

const CHIPS: Chip[] = [
  { id: "up5", label: "涨幅>5%", apply: { change_pct_min: 5 } },
  { id: "down5", label: "跌幅>5%", apply: { change_pct_max: -5 } },
  { id: "turn10", label: "换手>10%", apply: { turnover_rate_min: 10 } },
  { id: "cap100", label: "市值<100亿", apply: { market_cap_max: 100 } },
  { id: "cap500", label: "市值<500亿", apply: { market_cap_max: 500 } },
  { id: "pe30", label: "PE<30", apply: { pe_max: 30 } },
];

const COLS: { key: string; label: string; numeric?: boolean }[] = [
  { key: "symbol", label: "代码" },
  { key: "name", label: "名称" },
  { key: "latest", label: "最新价", numeric: true },
  { key: "change_pct", label: "涨跌幅", numeric: true },
  { key: "volume", label: "成交量", numeric: true },
  { key: "turnover", label: "成交额", numeric: true },
  { key: "turnover_rate", label: "换手率", numeric: true },
  { key: "pe", label: "PE", numeric: true },
  { key: "pb", label: "PB", numeric: true },
  { key: "total_market_cap_yi", label: "总市值(亿)", numeric: true },
  { key: "industry", label: "行业" },
];

function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("zh-CN", {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  });
}

export function StocksPage() {
  const navigate = useNavigate();
  const [keyword, setKeyword] = useState("");
  const [industry, setIndustry] = useState("");
  const [industries, setIndustries] = useState<{ industry: string; count: number }[]>([]);
  const [activeChips, setActiveChips] = useState<Set<string>>(new Set());
  const [sort, setSort] = useState("change_pct");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);
  const [size] = useState(100);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<StockRow[]>([]);
  const [meta, setMeta] = useState<{
    snapshot_time: string | null;
    source: string;
    session_active?: boolean;
    data_label?: string;
  }>({ snapshot_time: null, source: "" });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [agentPrompt, setAgentPrompt] = useState(
    "帮我找市值100亿以下、今天涨幅大于5%、PE小于30的股票",
  );
  const [batchBusy, setBatchBusy] = useState(false);

  const chipFilters = useMemo(() => {
    const f: Record<string, number | string> = {};
    for (const c of CHIPS) {
      if (activeChips.has(c.id)) Object.assign(f, c.apply);
    }
    return f;
  }, [activeChips]);

  const loadIndustries = useCallback(async () => {
    const res = await fetch("/api/stocks/industries");
    if (!res.ok) return;
    const data = await res.json();
    setIndustries(data.items || []);
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const qs = new URLSearchParams();
      qs.set("page", String(page));
      qs.set("size", String(size));
      qs.set("sort", sort);
      qs.set("order", order);
      if (keyword.trim()) qs.set("keyword", keyword.trim());
      if (industry) qs.set("industry", industry);
      for (const [k, v] of Object.entries(chipFilters)) {
        qs.set(k, String(v));
      }
      const res = await fetch(`/api/stocks?${qs.toString()}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setItems(data.items || []);
      setTotal(data.total || 0);
      setMeta({
        snapshot_time: data.snapshot_time,
        source: data.source,
        session_active: data.session_active,
        data_label: data.data_label,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setItems([]);
    } finally {
      setLoading(false);
    }
  }, [page, size, sort, order, keyword, industry, chipFilters]);

  useEffect(() => {
    void loadIndustries();
  }, [loadIndustries]);

  useEffect(() => {
    void load();
  }, [load]);

  const toggleChip = (id: string) => {
    setPage(1);
    setActiveChips((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  };

  const toggleSort = (key: string) => {
    if (sort === key) {
      setOrder((o) => (o === "desc" ? "asc" : "desc"));
    } else {
      setSort(key === "total_market_cap_yi" ? "total_market_cap" : key);
      setOrder("desc");
    }
    setPage(1);
  };

  const toggleSelect = (sym: string) => {
    setSelected((prev) => {
      const next = new Set(prev);
      if (next.has(sym)) next.delete(sym);
      else next.add(sym);
      return next;
    });
  };

  const toggleAllPage = () => {
    const pageSyms = items.map((i) => i.symbol);
    const allOn = pageSyms.every((s) => selected.has(s));
    setSelected((prev) => {
      const next = new Set(prev);
      if (allOn) pageSyms.forEach((s) => next.delete(s));
      else pageSyms.forEach((s) => next.add(s));
      return next;
    });
  };

  const addWatchlist = async (symbols: string[]) => {
    if (symbols.length === 0) return;
    setBatchBusy(true);
    try {
      const res = await fetch("/api/memory/watchlist/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbols }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      window.alert(`已加入自选 ${data.added} 只`);
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBatchBusy(false);
    }
  };

  const openChat = (message: string) => {
    navigate(`/chat?q=${encodeURIComponent(message)}`);
  };

  const pages = Math.max(1, Math.ceil(total / size));
    const asofBadge = (() => {
      if (!meta.snapshot_time) return "数据截至 —";
      const d = new Date(meta.snapshot_time);
      if (Number.isNaN(d.getTime())) return formatDataAsOf(meta.snapshot_time);
      const hh = String(d.getHours()).padStart(2, "0");
      const mi = String(d.getMinutes()).padStart(2, "0");
      const ss = String(d.getSeconds()).padStart(2, "0");
      return `数据截至 ${hh}:${mi}:${ss}`;
    })();

  return (
    <div className="mx-auto flex max-w-[1400px] flex-col gap-4 lg:flex-row">
      <div className="min-w-0 flex-1 space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-page font-semibold text-ink">行情中心</h1>
            <p className="mt-1 text-[13px] text-muted">
              全 A 快照筛选 · Agent 选股工作台
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={meta.session_active ? "fresh" : "warn"}>
              {meta.data_label || (meta.session_active ? "交易时段实时" : "最近收盘数据")}
            </Badge>
            <Badge tone="muted">{asofBadge}</Badge>
            <Button variant="secondary" size="sm" onClick={() => void load()} disabled={loading}>
              {loading ? "加载中…" : "刷新"}
            </Button>
          </div>
        </div>

        {!meta.session_active && meta.snapshot_time ? (
          <p className="rounded-[8px] border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-warn">
            当前为非交易时段，展示最近收盘快照（{asofBadge}）。
          </p>
        ) : null}

        <div className="space-y-2 rounded-[8px] border border-line bg-panel p-3">
          <div className="flex flex-wrap gap-2">
            <input
              value={keyword}
              onChange={(e) => {
                setKeyword(e.target.value);
                setPage(1);
              }}
              placeholder="搜索代码 / 名称"
              className="min-w-[160px] flex-1 rounded-[8px] border border-line bg-elevated px-3 py-1.5 text-[13px] text-ink outline-none focus:border-accent-dim"
            />
            <select
              value={industry}
              onChange={(e) => {
                setIndustry(e.target.value);
                setPage(1);
              }}
              className="rounded-[8px] border border-line bg-elevated px-2 py-1.5 text-[13px] text-ink"
            >
              <option value="">全部行业</option>
              {industries.map((i) => (
                <option key={i.industry} value={i.industry}>
                  {i.industry} ({i.count})
                </option>
              ))}
            </select>
            <Button
              size="sm"
              variant="secondary"
              disabled={selected.size === 0 || batchBusy}
              onClick={() => void addWatchlist([...selected])}
            >
              批量加自选 ({selected.size})
            </Button>
          </div>
          <div className="flex flex-wrap gap-1.5">
            {CHIPS.map((c) => (
              <button
                key={c.id}
                type="button"
                onClick={() => toggleChip(c.id)}
                className={[
                  "rounded-[6px] border px-2 py-1 text-[12px] transition-colors",
                  activeChips.has(c.id)
                    ? "border-accent bg-elevated text-accent"
                    : "border-line text-muted hover:text-ink",
                ].join(" ")}
              >
                {c.label}
              </button>
            ))}
          </div>
        </div>

        {error ? (
          <p className="rounded-[8px] border border-up/30 bg-up/10 px-3 py-2 text-[13px] text-up">
            数据未接入或加载失败：{error}
            <button
              type="button"
              className="ml-2 text-accent underline"
              onClick={() => void fetch("/api/stocks/refresh", { method: "POST" }).then(() => load())}
            >
              强制刷新快照
            </button>
          </p>
        ) : null}

        {!loading && items.length === 0 && !error ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            无匹配结果。放宽筛选条件，或等待快照首次入库。
          </p>
        ) : null}

        <div className="overflow-x-auto rounded-[8px] border border-line bg-panel">
          <Table>
            <THead>
              <TR>
                <TH>
                  <input
                    type="checkbox"
                    checked={items.length > 0 && items.every((i) => selected.has(i.symbol))}
                    onChange={toggleAllPage}
                    aria-label="全选本页"
                  />
                </TH>
                {COLS.map((c) => (
                  <TH
                    key={c.key}
                    className={c.numeric ? "cursor-pointer text-right" : "cursor-pointer"}
                    onClick={() => toggleSort(c.key)}
                  >
                    {c.label}
                    {sort === c.key ||
                    (c.key === "total_market_cap_yi" && sort === "total_market_cap")
                      ? order === "desc"
                        ? " ↓"
                        : " ↑"
                      : ""}
                  </TH>
                ))}
              </TR>
            </THead>
            <TBody>
              {items.map((row) => {
                const up = (row.change_pct ?? 0) >= 0;
                return (
                  <TR
                    key={row.symbol}
                    onClick={() =>
                      openChat(`分析一下 #${row.symbol} ${row.name}，给出研究要点。`)
                    }
                  >
                    <TD
                      onClick={(e) => {
                        e.stopPropagation();
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={selected.has(row.symbol)}
                        onChange={() => toggleSelect(row.symbol)}
                      />
                    </TD>
                    <TD className="font-num text-accent">{row.symbol}</TD>
                    <TD>{row.name}</TD>
                    <TD className={`text-right font-num ${up ? "text-up" : "text-down"}`}>
                      {fmtNum(row.latest)}
                    </TD>
                    <TD className={`text-right font-num ${up ? "text-up" : "text-down"}`}>
                      {row.change_pct == null
                        ? "—"
                        : `${row.change_pct >= 0 ? "+" : ""}${fmtNum(row.change_pct)}%`}
                    </TD>
                    <TD className="text-right font-num">{fmtNum(row.volume, 0)}</TD>
                    <TD className="text-right font-num">{fmtNum(row.turnover, 0)}</TD>
                    <TD className="text-right font-num">
                      {row.turnover_rate == null ? "—" : `${fmtNum(row.turnover_rate)}%`}
                    </TD>
                    <TD className="text-right font-num">{fmtNum(row.pe)}</TD>
                    <TD className="text-right font-num">{fmtNum(row.pb)}</TD>
                    <TD className="text-right font-num">{fmtNum(row.total_market_cap_yi)}</TD>
                    <TD className="text-muted">{row.industry || "—"}</TD>
                  </TR>
                );
              })}
            </TBody>
          </Table>
        </div>

        <div className="flex items-center justify-between text-[12px] text-muted">
          <span>
            共 {total} 只 · 第 {page}/{pages} 页
          </span>
          <div className="flex gap-2">
            <Button
              size="sm"
              variant="secondary"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
            >
              上一页
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={page >= pages}
              onClick={() => setPage((p) => p + 1)}
            >
              下一页
            </Button>
          </div>
        </div>
      </div>

      <aside className="w-full shrink-0 space-y-3 lg:w-[320px]">
        <div className="rounded-[8px] border border-line bg-panel p-4">
          <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
            Agent 选股
          </h2>
          <p className="mt-2 text-[12px] text-muted">
            自然语言条件 → 策略经理调度 screen_stocks → 生成带证据链的推荐清单。
          </p>
          <textarea
            value={agentPrompt}
            onChange={(e) => setAgentPrompt(e.target.value)}
            rows={5}
            className="mt-3 w-full resize-none rounded-[8px] border border-line bg-elevated px-3 py-2 text-[13px] text-ink outline-none focus:border-accent-dim"
          />
          <Button
            className="mt-3 w-full"
            size="sm"
            onClick={() => openChat(agentPrompt.trim())}
            disabled={!agentPrompt.trim()}
          >
            发起选股会话
          </Button>
          <div className="mt-3 space-y-1 text-[11px] text-muted">
            <p>快捷：</p>
            <button
              type="button"
              className="block text-left text-accent hover:underline"
              onClick={() =>
                setAgentPrompt("帮我找市值100亿以下、涨幅大于5%的股票")
              }
            >
              市值&lt;100亿且涨幅&gt;5%
            </button>
            <button
              type="button"
              className="block text-left text-accent hover:underline"
              onClick={() =>
                setAgentPrompt("筛选换手率大于10%、量比大于2、PE小于40的放量上涨票")
              }
            >
              放量换手+低估值
            </button>
          </div>
        </div>
        <p className="text-[11px] text-muted">
          点击表格行将预填会话「#标的」。批量加自选后可在{" "}
          <Link className="text-accent" to="/">
            工作台
          </Link>{" "}
          看板查看。
        </p>
        {meta.source?.includes("demo") ? <DemoDataBanner /> : null}
      </aside>
    </div>
  );
}
