import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import {
  Badge,
  Banner,
  Button,
  DemoDataBanner,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "../components/ui";
import { CapitalFlowPanel } from "../components/CapitalFlowPanel";
import { Sparkline } from "../components/Sparkline";
import { TagAssignPicker } from "../components/TagAssignPicker";
import { formatCnDateTime, formatDataAsOf } from "../lib/dataAsOf";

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
  pb_note?: string | null;
  pb_label?: string | null;
  industry_note?: string | null;
  total_market_cap: number | null;
  total_market_cap_yi: number | null;
  industry: string;
  snapshot_time: string | null;
  source: string;
  boards?: { id: string; name: string; type: string }[];
  tags?: { id: string; name: string; color?: string | null }[];
};

type BoardOpt = { id: string; name: string; type: string; member_count?: number };
type TagOpt = { id: string; name: string; color?: string | null; member_count?: number };

const BOARD_TYPE_LABEL: Record<string, string> = {
  concept: "概念",
  region: "地域",
  style: "风格",
};

type Chip = {
  id: string;
  label: string;
  apply: Record<string, number | string>;
  needsFields?: string[];
};

const CHIPS: Chip[] = [
  { id: "up5", label: "涨幅>5%", apply: { change_pct_min: 5 } },
  { id: "down5", label: "跌幅>5%", apply: { change_pct_max: -5 } },
  { id: "turn10", label: "换手率>10%", apply: { turnover_rate_min: 10 }, needsFields: ["turnover_rate"] },
  { id: "cap100", label: "总市值<100亿", apply: { market_cap_max: 100 }, needsFields: ["total_market_cap"] },
  { id: "cap500", label: "总市值<500亿", apply: { market_cap_max: 500 }, needsFields: ["total_market_cap"] },
  { id: "pe30", label: "市盈率(PE)<30", apply: { pe_max: 30 }, needsFields: ["pe"] },
];

const COLS: {
  key: string;
  label: string;
  hint?: string;
  numeric?: boolean;
  limitedField?: string;
  sortable?: boolean;
}[] = [
  { key: "symbol", label: "代码", hint: "证券代码" },
  { key: "name", label: "名称", hint: "证券简称" },
  { key: "latest", label: "最新价", hint: "最近成交价（元）", numeric: true },
  { key: "change_pct", label: "涨跌幅", hint: "相对昨收的涨跌百分比", numeric: true },
  { key: "intraday", label: "分时", sortable: false },
  { key: "volume", label: "成交量", hint: "成交股数", numeric: true },
  { key: "turnover", label: "成交额", hint: "成交金额（元）", numeric: true },
  {
    key: "turnover_rate",
    label: "换手率",
    hint: "换手率：当日成交量 ÷ 流通股本，反映交易活跃度",
    numeric: true,
    limitedField: "turnover_rate",
  },
  {
    key: "pe",
    label: "市盈率(PE)",
    hint: "市盈率 PE（动态）：最新价 ÷ 每股收益(TTM)，衡量估值高低",
    numeric: true,
    limitedField: "pe",
  },
  {
    key: "pb",
    label: "市净率(PB)",
    hint: "市净率 PB：最新价 ÷ 每股净资产，衡量相对账面价值的溢价",
    numeric: true,
    limitedField: "pb",
  },
  {
    key: "total_market_cap_yi",
    label: "总市值(亿)",
    hint: "总市值：最新价 × 总股本（亿元）",
    numeric: true,
    limitedField: "total_market_cap",
  },
  { key: "industry", label: "行业", hint: "所属行业分类", limitedField: "industry" },
  { key: "boards", label: "板块", hint: "概念/地域/风格板块" },
  { key: "tags", label: "标签", hint: "自定义标签" },
];

type SourceCapabilities = {
  limited?: boolean;
  source_label?: string;
  unsupported_fields?: string[];
  unsupported_labels?: string[];
  banner?: string | null;
  field_notes?: Record<string, string>;
};

type SparkItem = { points: { t: string; c: number }[]; prev_close: number | null };

/** Exactly one UI phase at a time for the status strip. */
type LoadPhase = "idle" | "initial" | "refreshing" | "failed";

function fmtNum(v: number | null | undefined, digits = 2): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  return Number(v).toLocaleString("zh-CN", {
    maximumFractionDigits: digits,
    minimumFractionDigits: digits,
  });
}

function setsEqual(a: Set<string>, b: Set<string>): boolean {
  if (a.size !== b.size) return false;
  for (const x of a) if (!b.has(x)) return false;
  return true;
}

export function StocksPage() {
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const pageTab: "screen" | "capital" =
    searchParams.get("tab") === "capital" ? "capital" : "screen";
  const setPageTab = useCallback(
    (id: "screen" | "capital") => {
      setSearchParams(
        (prev) => {
          const next = new URLSearchParams(prev);
          if (id === "capital") next.set("tab", "capital");
          else next.delete("tab");
          return next;
        },
        { replace: true },
      );
    },
    [setSearchParams],
  );
  const [keyword, setKeyword] = useState("");
  const [industry, setIndustry] = useState("");
  const [industries, setIndustries] = useState<{ industry: string; count: number }[]>([]);
  const [boardOpts, setBoardOpts] = useState<BoardOpt[]>([]);
  const [tagOpts, setTagOpts] = useState<TagOpt[]>([]);
  const [selectedBoards, setSelectedBoards] = useState<string[]>([]);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [activeChips, setActiveChips] = useState<Set<string>>(new Set());
  const [sort, setSort] = useState("change_pct");
  const [order, setOrder] = useState<"asc" | "desc">("desc");
  const [page, setPage] = useState(1);
  const [size] = useState(100);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<StockRow[]>([]);
  const [spark, setSpark] = useState<Record<string, SparkItem>>({});
  const [meta, setMeta] = useState<{
    snapshot_time: string | null;
    source: string;
    session_active?: boolean;
    data_label?: string;
    snapshot_count?: number;
    view_mode?: string;
    as_of?: string | null;
    capabilities?: SourceCapabilities;
  }>({ snapshot_time: null, source: "" });
  const [asOf, setAsOf] = useState<string>(""); // "" = live
  const [tradeDates, setTradeDates] = useState<{ trade_date: string; count: number }[]>([]);
  const [phase, setPhase] = useState<LoadPhase>("initial");
  const [error, setError] = useState<string | null>(null);
  const [lastRefreshError, setLastRefreshError] = useState<string | null>(null);
  const [showTips, setShowTips] = useState(false);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [agentPrompt, setAgentPrompt] = useState(
    "帮我找市值100亿以下、今天涨幅大于5%、市盈率(PE)小于30的股票",
  );
  const [batchBusy, setBatchBusy] = useState(false);
  const [refreshStatus, setRefreshStatus] = useState<string>("idle");
  const [tagPicker, setTagPicker] = useState<{
    symbols: string[];
    mode: "assign" | "remove";
  } | null>(null);

  /** Strip unsupported chips once per capability signature — avoid load↔chip loops. */
  const strippedCapsKeyRef = useRef<string>("");
  const pollTimerRef = useRef<number | null>(null);
  const hasLoadedOnceRef = useRef(false);
  const pbEnrichPollRef = useRef<number | null>(null);
  const pbEnrichTriesRef = useRef(0);
  const sparkAbortRef = useRef<AbortController | null>(null);
  const sparkDebounceRef = useRef<number | null>(null);

  const chipFilters = useMemo(() => {
    const f: Record<string, number | string> = {};
    for (const c of CHIPS) {
      if (activeChips.has(c.id)) Object.assign(f, c.apply);
    }
    return f;
  }, [activeChips]);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current != null) {
      window.clearInterval(pollTimerRef.current);
      pollTimerRef.current = null;
    }
  }, []);

  const loadIndustries = useCallback(async () => {
    const qs = asOf ? `?as_of=${encodeURIComponent(asOf)}` : "";
    const res = await fetch(`/api/stocks/industries${qs}`);
    if (!res.ok) return;
    const data = await res.json();
    setIndustries(data.items || []);
  }, [asOf]);

  const loadClassificationOpts = useCallback(async () => {
    try {
      const [bRes, tRes] = await Promise.all([fetch("/api/boards"), fetch("/api/tags")]);
      if (bRes.ok) {
        const b = await bRes.json();
        setBoardOpts(b.items || []);
      }
      if (tRes.ok) {
        const t = await tRes.json();
        setTagOpts(t.items || []);
      }
    } catch {
      /* soft */
    }
  }, []);

  const loadTradeDates = useCallback(async () => {
    const res = await fetch("/api/stocks/trade-dates?limit=90");
    if (!res.ok) return;
    const data = await res.json();
    setTradeDates(data.items || []);
  }, []);

  const applyUnsupportedChipStrip = useCallback((unsupported: string[]) => {
    const key = unsupported.slice().sort().join(",");
    if (!key) {
      strippedCapsKeyRef.current = "";
      return;
    }
    if (strippedCapsKeyRef.current === key) return;
    strippedCapsKeyRef.current = key;

    setActiveChips((prev) => {
      const next = new Set(prev);
      let changed = false;
      for (const c of CHIPS) {
        if (c.needsFields?.some((f) => unsupported.includes(f)) && next.has(c.id)) {
          next.delete(c.id);
          changed = true;
        }
      }
      return changed ? next : prev;
    });
    if (unsupported.includes("industry")) {
      setIndustry((prev) => (prev ? "" : prev));
    }
  }, []);

  const load = useCallback(async (opts?: { quiet?: boolean }) => {
    const quiet = Boolean(opts?.quiet);
    if (!quiet && !hasLoadedOnceRef.current) {
      setPhase("initial");
    }
    setError(null);
    try {
      const qs = new URLSearchParams();
      qs.set("page", String(page));
      qs.set("size", String(size));
      qs.set("sort", sort);
      qs.set("order", order);
      if (quiet) qs.set("skip_refresh", "1");
      // After first successful load, skip refresh kick on filter/page changes
      else if (hasLoadedOnceRef.current) qs.set("skip_refresh", "1");
      if (keyword.trim()) qs.set("keyword", keyword.trim());
      if (industry) qs.set("industry", industry);
      if (selectedBoards.length) qs.set("boards", selectedBoards.join(","));
      if (selectedTags.length) qs.set("tags", selectedTags.join(","));
      if (asOf) qs.set("as_of", asOf);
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
        snapshot_count: data.snapshot_count,
        view_mode: data.view_mode,
        as_of: data.as_of,
        capabilities: data.capabilities,
      });
      const unsupported: string[] = data.capabilities?.unsupported_fields || [];
      applyUnsupportedChipStrip(unsupported);

      const rs = String(data.refresh_status || "idle");
      setRefreshStatus(rs);
      const errMsg =
        typeof data.last_refresh_error === "string" && data.last_refresh_error
          ? data.last_refresh_error
          : null;
      setLastRefreshError(errMsg);

      const hasItems = Boolean((data.items || []).length || data.snapshot_count > 0);
      hasLoadedOnceRef.current = true;
      const empty = !hasItems;
      const hardRefreshing =
        rs === "refreshing" || (Boolean(data.refresh_in_progress) && rs !== "stale_refreshing");
      const softRefreshing = rs === "stale_refreshing" && hasItems;
      if (hardRefreshing && !quiet) {
        setPhase("refreshing");
      } else if (empty && errMsg) {
        setPhase("failed");
      } else {
        // Keep idle when we already have rows and only a soft background refresh
        setPhase("idle");
        if (softRefreshing) setRefreshStatus("stale_refreshing");
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setItems([]);
      setLastRefreshError(null);
      setPhase("failed");
    }
  }, [
    page,
    size,
    sort,
    order,
    keyword,
    industry,
    selectedBoards,
    selectedTags,
    chipFilters,
    asOf,
    applyUnsupportedChipStrip,
  ]);

  const startRefreshPolling = useCallback(() => {
    stopPolling();
    setPhase("refreshing");
    pollTimerRef.current = window.setInterval(() => {
      void (async () => {
        try {
          const res = await fetch("/api/stocks/refresh-status");
          if (!res.ok) return;
          const data = await res.json();
          const st = String(data.status || "idle");
          setRefreshStatus(st);
          if (data.last_error) setLastRefreshError(String(data.last_error));
          if (st === "idle") {
            stopPolling();
            await load({ quiet: true });
            await loadTradeDates();
          }
        } catch {
          /* keep polling */
        }
      })();
    }, 5000);
  }, [load, loadTradeDates, stopPolling]);

  const manualRefresh = useCallback(async () => {
    setShowTips(false);
    setError(null);
    setPhase("refreshing");
    try {
      const res = await fetch("/api/stocks/refresh", { method: "POST" });
      const data = await res.json().catch(() => ({}));
      if (!res.ok && data.ok === false) {
        const reason =
          (typeof data.error === "string" && data.error) ||
          (typeof data.detail === "string" && data.detail) ||
          `HTTP ${res.status}`;
        setLastRefreshError(reason);
        setPhase("failed");
        return;
      }
      setRefreshStatus(String(data.status || data.refresh_status || "refreshing"));
      startRefreshPolling();
    } catch (e) {
      setLastRefreshError(e instanceof Error ? e.message : String(e));
      setPhase("failed");
    }
  }, [startRefreshPolling]);

  useEffect(() => {
    void loadIndustries();
  }, [loadIndustries]);

  useEffect(() => {
    void loadClassificationOpts();
  }, [loadClassificationOpts]);

  useEffect(() => {
    void loadTradeDates();
  }, [loadTradeDates]);

  useEffect(() => {
    void load();
  }, [load]);

  // When list reports background refresh, poll until idle then reload once
  useEffect(() => {
    if (phase === "refreshing" && pollTimerRef.current == null && !asOf) {
      startRefreshPolling();
    }
    return () => {
      /* keep polling across filter changes; cleaned on unmount */
    };
  }, [phase, asOf, startRefreshPolling]);

  useEffect(() => () => stopPolling(), [stopPolling]);

  useEffect(() => {
    if (pageTab !== "screen" || items.length === 0) {
      setSpark({});
      return;
    }

    const syms = items.map((i) => i.symbol).slice(0, 100);
    if (sparkDebounceRef.current != null) {
      window.clearTimeout(sparkDebounceRef.current);
    }

    sparkDebounceRef.current = window.setTimeout(() => {
      sparkAbortRef.current?.abort();
      const ac = new AbortController();
      sparkAbortRef.current = ac;
      const qs = new URLSearchParams({ symbols: syms.join(",") });
      void (async () => {
        try {
          const res = await fetch(`/api/stocks/intraday-spark?${qs.toString()}`, {
            signal: ac.signal,
          });
          if (!res.ok) {
            if (!ac.signal.aborted) setSpark({});
            return;
          }
          const data = (await res.json()) as { items?: Record<string, SparkItem> };
          if (!ac.signal.aborted) setSpark(data.items || {});
        } catch {
          if (!ac.signal.aborted) setSpark({});
        }
      })();
    }, 200);

    return () => {
      if (sparkDebounceRef.current != null) {
        window.clearTimeout(sparkDebounceRef.current);
        sparkDebounceRef.current = null;
      }
      sparkAbortRef.current?.abort();
    };
  }, [pageTab, items]);

  const needsPbEnrichPoll = useMemo(() => {
    const src = meta.source || "";
    const limitedSrc =
      src.includes("spot_tx") ||
      src.includes("tencent") ||
      src.includes("sina");
    // Poll while key fields still missing on the visible page
    return Boolean(
      limitedSrc &&
        !asOf &&
        items.some(
          (r) =>
            r.pb == null ||
            r.pe == null ||
            r.turnover_rate == null ||
            r.total_market_cap_yi == null,
        ),
    );
  }, [meta.source, asOf, items]);

  // Quietly reload while TX/Sina PB enrichment fills visible rows
  useEffect(() => {
    if (pbEnrichPollRef.current != null) {
      window.clearInterval(pbEnrichPollRef.current);
      pbEnrichPollRef.current = null;
    }
    if (!needsPbEnrichPoll || phase === "refreshing") {
      pbEnrichTriesRef.current = 0;
      return;
    }
    pbEnrichTriesRef.current = 0;
    pbEnrichPollRef.current = window.setInterval(() => {
      pbEnrichTriesRef.current += 1;
      if (pbEnrichTriesRef.current > 6) {
        if (pbEnrichPollRef.current != null) {
          window.clearInterval(pbEnrichPollRef.current);
          pbEnrichPollRef.current = null;
        }
        return;
      }
      void load({ quiet: true });
    }, 8000);
    return () => {
      if (pbEnrichPollRef.current != null) {
        window.clearInterval(pbEnrichPollRef.current);
        pbEnrichPollRef.current = null;
      }
    };
  }, [needsPbEnrichPoll, phase, load]);

  const unsupportedFields = useMemo(() => {
    const fromCaps = meta.capabilities?.unsupported_fields;
    if (fromCaps != null) return new Set(fromCaps);
    const src = meta.source || "";
    if (src.includes("sina")) {
      return new Set(["turnover_rate", "pe", "pb", "total_market_cap", "industry"]);
    }
    if (src.includes("spot_tx") || src.includes("tencent")) {
      return new Set(["pb", "industry"]);
    }
    return new Set<string>();
  }, [meta.capabilities, meta.source]);

  const sourceLimited =
    unsupportedFields.size > 0 || Boolean(meta.capabilities?.limited);
  const capabilityBanner =
    meta.capabilities?.banner ||
    (sourceLimited
      ? meta.source?.includes("spot_tx") || meta.source?.includes("tencent")
        ? "当前来源为腾讯，市净率(PB)/行业为补充计算或映射，东财恢复后为官方口径"
        : `当前来源为${meta.capabilities?.source_label || "新浪"}，该源不提供换手率/市盈率(PE)/市净率(PB)/市值/行业；恢复东财后自动补全`
      : null);

  const toggleChip = (id: string) => {
    const chip = CHIPS.find((c) => c.id === id);
    if (chip?.needsFields?.some((f) => unsupportedFields.has(f))) return;
    setPage(1);
    setActiveChips((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return setsEqual(prev, next) ? prev : next;
    });
  };

  const toggleSort = (key: string) => {
    if (key === "boards" || key === "tags" || key === "intraday") return;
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

  const openTagPicker = (symbols: string[], mode: "assign" | "remove" = "assign") => {
    if (symbols.length === 0) return;
    setTagPicker({ symbols, mode });
  };

  const assignTagToSymbols = async (symbols: string[], tag: string) => {
    if (symbols.length === 0) return;
    const name = tag.trim();
    if (!name) return;
    setBatchBusy(true);
    try {
      const res = await fetch("/api/tags/assign", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          symbols,
          tag: name,
          reason: "行情中心手动打标",
          created_by: "user",
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(
          (typeof data.detail === "string" && data.detail) ||
            (typeof data.error === "string" && data.error) ||
            (await res.text().catch(() => `HTTP ${res.status}`)),
        );
      }
      setTagPicker(null);
      await loadClassificationOpts();
      await load({ quiet: true });
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBatchBusy(false);
    }
  };

  const removeTagFromSymbols = async (symbols: string[], tag: string) => {
    if (symbols.length === 0) return;
    const name = tag.trim();
    if (!name) return;
    if (!window.confirm(`从 ${symbols.length} 只股票移除标签「${name}」？`)) return;
    setBatchBusy(true);
    try {
      const res = await fetch("/api/tags/remove", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ symbols, tag: name }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        throw new Error(
          (typeof data.detail === "string" && data.detail) ||
            (typeof data.error === "string" && data.error) ||
            (await res.text().catch(() => `HTTP ${res.status}`)),
        );
      }
      setTagPicker(null);
      await loadClassificationOpts();
      await load({ quiet: true });
    } catch (e) {
      window.alert(e instanceof Error ? e.message : String(e));
    } finally {
      setBatchBusy(false);
    }
  };

  const boardsByType = useMemo(() => {
    const g: Record<string, BoardOpt[]> = { concept: [], region: [], style: [] };
    for (const b of boardOpts) {
      const t = b.type in g ? b.type : "concept";
      g[t].push(b);
    }
    return g;
  }, [boardOpts]);

  const openChat = (message: string) => {
    navigate(`/chat?q=${encodeURIComponent(message)}`);
  };

  const pages = Math.max(1, Math.ceil(total / size));
  const asofBadge = (() => {
    if (!meta.snapshot_time) return "数据截至 —";
    // 必须带日期：维护停更多日后仅显示 15:00:00 无法判断是哪一交易日
    const stamp = formatCnDateTime(meta.snapshot_time);
    if (stamp === "—") return formatDataAsOf(meta.snapshot_time).replace(/^截至/, "数据截至");
    return `数据截至 ${stamp}`;
  })();
  const sourceBadge = (() => {
    const s = meta.source || "";
    if (!s || asOf) return null;
    if (s.includes("sina")) return { label: "来源·新浪", tone: "warn" as const };
    if (s.includes("spot_em")) return { label: "来源·东财", tone: "info" as const };
    if (s.startsWith("alphaflow.demo")) return { label: "来源·演示", tone: "muted" as const };
    return { label: `来源·${s}`, tone: "muted" as const };
  })();

  return (
    <div className="flex w-full flex-col gap-4 lg:flex-row">
      <div className="min-w-0 flex-1 space-y-4">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-page font-semibold text-ink">行情中心</h1>
            <p className="mt-1 text-[13px] text-muted">
              全 A 快照筛选 · Agent 选股工作台
            </p>
            <div className="mt-3 flex gap-1 border-b border-line">
              {(
                [
                  ["screen", "行情筛选"],
                  ["capital", "资金流向"],
                ] as const
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setPageTab(id)}
                  className={[
                    "border-b-2 px-3 py-1.5 text-[13px]",
                    pageTab === id
                      ? "border-accent text-accent"
                      : "border-transparent text-muted hover:text-ink",
                  ].join(" ")}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {pageTab === "screen" ? (
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone={asOf || meta.view_mode === "eod" ? "warn" : meta.session_active ? "fresh" : "info"}>
              {asOf
                ? `${asOf} 收盘`
                : meta.data_label || "实时快照"}
            </Badge>
            <select
              value={asOf}
              onChange={(e) => {
                setAsOf(e.target.value);
                setPage(1);
              }}
              className="rounded-[8px] border border-line bg-elevated px-2 py-1 text-[12px] text-ink"
              title="日期回看"
            >
              <option value="">实时快照（最新）</option>
              {tradeDates.map((d) => (
                <option key={d.trade_date} value={d.trade_date}>
                  {d.trade_date} 收盘（{d.count}）
                </option>
              ))}
            </select>
            {!asOf ? <Badge tone="muted">{asofBadge}</Badge> : null}
            {sourceBadge ? (
              <Badge tone={sourceBadge.tone} title={meta.source}>
                {sourceBadge.label}
              </Badge>
            ) : null}
            <Button
              variant="secondary"
              size="sm"
              onClick={() => void manualRefresh()}
              disabled={phase === "refreshing" || !!asOf}
              title={asOf ? "历史收盘不可刷新；请切回实时快照" : undefined}
            >
              {phase === "refreshing" ? "刷新中…" : "手动刷新"}
            </Button>
          </div>
          ) : null}
        </div>

        {pageTab === "capital" ? (
          <CapitalFlowPanel />
        ) : (
        <>
        {asOf ? (
          <p className="rounded-[8px] border border-accent-dim/40 bg-elevated px-3 py-2 text-[12px] text-ink">
            当前查看：<span className="font-num text-accent">{asOf} 收盘</span>
            （stock_daily 全市场归档）。切换下拉框可回「实时快照」。
          </p>
        ) : !meta.session_active && meta.snapshot_time ? (
          <p className="rounded-[8px] border border-warn/30 bg-warn/10 px-3 py-2 text-[12px] text-warn">
            当前为非交易时段，展示<strong className="mx-1">实时快照</strong>
            （内容为最近收盘板，{asofBadge}）。
          </p>
        ) : null}

        {phase === "initial" || phase === "refreshing" ? (
          <p className="rounded-[8px] border border-info/30 bg-info/10 px-3 py-2 text-[13px] text-info">
            {phase === "initial" && items.length > 0
              ? "正在加载行情快照…"
              : `正在刷新行情快照（可能需要1–2分钟）${
                  refreshStatus === "stale_refreshing" ? " — 先展示现有数据，后台更新中" : ""
                }…`}
          </p>
        ) : null}

        {phase === "idle" && refreshStatus === "stale_refreshing" && !asOf ? (
          <p className="rounded-[8px] border border-line bg-elevated px-3 py-1.5 text-[12px] text-muted">
            后台正在更新快照，当前仍展示已有数据…
          </p>
        ) : null}

        {phase === "failed" ? (
          <Banner
            tone="up"
            action={
              <div className="flex shrink-0 flex-col items-end gap-1.5 sm:flex-row">
                <Button
                  size="sm"
                  variant="secondary"
                  onClick={() => void manualRefresh()}
                >
                  手动刷新
                </Button>
                <Link
                  to="/logs?file=scheduler.log"
                  className="inline-flex items-center rounded-[8px] border border-line px-2.5 py-1 text-[12px] text-accent hover:border-accent-dim"
                >
                  查看快照日志
                </Link>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setShowTips((v) => !v)}
                >
                  {showTips ? "收起排查建议" : "查看排查建议"}
                </Button>
              </div>
            }
          >
            <p className="font-medium text-up">
              行情数据加载失败：{error || lastRefreshError}
            </p>
            {showTips ? (
              <ul className="mt-2 list-disc space-y-1 pl-4 text-[12px] text-ink/90">
                <li>
                  优先检查本机能否访问东方财富 <code className="font-num">push2*.eastmoney.com</code>
                  （出现 RemoteDisconnected / ProxyError 时，多半是代理工具 TUN
                  模式劫持：请关闭 TUN 或给行情域名配直连；系统会自动降级新浪源）
                </li>
                <li>确认 PostgreSQL 可用，且 <code className="font-num">stock_snapshots</code> 表存在</li>
                <li>
                  表结构异常时执行{" "}
                  <code className="font-num text-accent">uv run --no-sync alembic upgrade head</code>
                </li>
                <li>
                  依赖损坏时执行 <code className="font-num text-accent">uv sync --link-mode=copy</code>
                  ，再用 <code className="font-num text-accent">uv run --no-sync alphaflow restart</code>
                </li>
              </ul>
            ) : null}
          </Banner>
        ) : null}

        {phase === "idle" && items.length === 0 && !error && !lastRefreshError ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            无匹配结果。放宽筛选条件，或等待快照首次入库。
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
              disabled={unsupportedFields.has("industry")}
              title={
                unsupportedFields.has("industry")
                  ? "当前数据源不提供行业字段"
                  : undefined
              }
              className={[
                "rounded-[8px] border border-line bg-elevated px-2 py-1.5 text-[13px] text-ink",
                unsupportedFields.has("industry") ? "cursor-not-allowed opacity-45" : "",
              ].join(" ")}
            >
              <option value="">全部行业</option>
              {industries.map((i) => (
                <option key={i.industry} value={i.industry}>
                  {i.industry} ({i.count})
                </option>
              ))}
            </select>
            <select
              multiple
              value={selectedBoards}
              onChange={(e) => {
                const vals = Array.from(e.target.selectedOptions).map((o) => o.value);
                setSelectedBoards(vals);
                setPage(1);
              }}
              title="板块（多选，按住 Ctrl/Cmd）"
              className="min-w-[140px] max-w-[220px] rounded-[8px] border border-line bg-elevated px-2 py-1 text-[12px] text-ink"
              size={Math.min(6, Math.max(3, 1 + Object.values(boardsByType).reduce((n, a) => n + a.length, 0) > 0 ? 5 : 3))}
            >
              {(["concept", "region", "style"] as const).map((t) =>
                boardsByType[t]?.length ? (
                  <optgroup key={t} label={BOARD_TYPE_LABEL[t] || t}>
                    {boardsByType[t].map((b) => (
                      <option key={b.id} value={b.name}>
                        {b.name}
                        {b.member_count != null ? ` (${b.member_count})` : ""}
                      </option>
                    ))}
                  </optgroup>
                ) : null,
              )}
            </select>
            <select
              multiple
              value={selectedTags}
              onChange={(e) => {
                const vals = Array.from(e.target.selectedOptions).map((o) => o.value);
                setSelectedTags(vals);
                setPage(1);
              }}
              title="标签（多选）"
              className="min-w-[120px] max-w-[180px] rounded-[8px] border border-line bg-elevated px-2 py-1 text-[12px] text-ink"
              size={Math.min(5, Math.max(3, tagOpts.length || 3))}
            >
              {tagOpts.map((t) => (
                <option key={t.id} value={t.name}>
                  {t.name}
                  {t.member_count != null ? ` (${t.member_count})` : ""}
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
            <Button
              size="sm"
              variant="secondary"
              disabled={selected.size === 0 || batchBusy}
              onClick={() => openTagPicker([...selected], "assign")}
            >
              批量加标签 ({selected.size})
            </Button>
            <Button
              size="sm"
              variant="secondary"
              disabled={selected.size === 0 || batchBusy || tagOpts.length === 0}
              onClick={() => openTagPicker([...selected], "remove")}
            >
              批量摘标签 ({selected.size})
            </Button>
            <Link
              to="/tags"
              className="inline-flex items-center rounded-[8px] border border-line px-2.5 py-1 text-[12px] text-accent hover:border-accent-dim"
            >
              标签管理
            </Link>
          </div>
          {(selectedBoards.length > 0 || selectedTags.length > 0) && (
            <div className="flex flex-wrap gap-1.5 text-[11px] text-muted">
              {selectedBoards.map((n) => (
                <button
                  key={`b-${n}`}
                  type="button"
                  className="rounded border border-accent-dim bg-elevated px-1.5 py-0.5 text-accent"
                  onClick={() => {
                    setSelectedBoards((prev) => prev.filter((x) => x !== n));
                    setPage(1);
                  }}
                  title="移除板块筛选"
                >
                  板块:{n} ×
                </button>
              ))}
              {selectedTags.map((n) => (
                <button
                  key={`t-${n}`}
                  type="button"
                  className="rounded border border-line bg-elevated px-1.5 py-0.5"
                  onClick={() => {
                    setSelectedTags((prev) => prev.filter((x) => x !== n));
                    setPage(1);
                  }}
                  title="移除标签筛选"
                >
                  标签:{n} ×
                </button>
              ))}
            </div>
          )}
          <div className="flex flex-wrap gap-1.5">
            {CHIPS.map((c) => {
              const disabled = Boolean(
                c.needsFields?.some((f) => unsupportedFields.has(f)),
              );
              return (
                <button
                  key={c.id}
                  type="button"
                  disabled={disabled}
                  title={disabled ? "当前数据源不支持该筛选（字段缺失）" : undefined}
                  onClick={() => toggleChip(c.id)}
                  className={[
                    "rounded-[6px] border px-2 py-1 text-[12px] transition-colors",
                    disabled
                      ? "cursor-not-allowed border-line/50 text-muted/45"
                      : activeChips.has(c.id)
                        ? "border-accent bg-elevated text-accent"
                        : "border-line text-muted hover:text-ink",
                  ].join(" ")}
                >
                  {c.label}
                </button>
              );
            })}
          </div>
        </div>

        {capabilityBanner ? (
          <Banner tone="info">{capabilityBanner}</Banner>
        ) : null}

        {meta.source?.startsWith("alphaflow.demo") ? <DemoDataBanner /> : null}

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
                {COLS.map((c) => {
                  const limited =
                    Boolean(c.limitedField) && unsupportedFields.has(c.limitedField!);
                  const sortable =
                    c.sortable !== false && c.key !== "boards" && c.key !== "tags";
                  const intradayCol = c.key === "intraday";
                  return (
                    <TH
                      key={c.key}
                      className={[
                        c.numeric ? "text-right" : "",
                        sortable ? "cursor-pointer" : "",
                        limited ? "text-muted/55" : "",
                        intradayCol ? "hidden w-[110px] min-w-[110px] max-w-[110px] sm:table-cell" : "",
                      ].join(" ")}
                      title={
                        intradayCol
                          ? "当日分时（5分钟）"
                          : limited
                            ? `${c.hint || c.label}（当前数据源暂不提供，后台补全中）`
                            : c.hint || c.label
                      }
                      onClick={() => sortable && toggleSort(c.key)}
                    >
                      {limited ? `${c.label}¹` : c.label}
                      {sortable &&
                      (sort === c.key ||
                        (c.key === "total_market_cap_yi" && sort === "total_market_cap"))
                        ? order === "desc"
                          ? " ↓"
                          : " ↑"
                        : ""}
                    </TH>
                  );
                })}
              </TR>
            </THead>
            <TBody>
              {items.map((row) => {
                const up = (row.change_pct ?? 0) >= 0;
                return (
                  <TR
                    key={row.symbol}
                    onClick={() => navigate(`/stock/${encodeURIComponent(row.symbol)}`)}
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
                    <TD
                      className="hidden w-[110px] min-w-[110px] max-w-[110px] py-1 sm:table-cell"
                      onClick={(e) => e.stopPropagation()}
                    >
                      <Sparkline
                        points={spark[row.symbol]?.points ?? []}
                        prevClose={spark[row.symbol]?.prev_close ?? null}
                      />
                    </TD>
                    <TD className="text-right font-num">{fmtNum(row.volume, 0)}</TD>
                    <TD className="text-right font-num">{fmtNum(row.turnover, 0)}</TD>
                    <TD
                      className="text-right font-num"
                      title={
                        unsupportedFields.has("turnover_rate") && row.turnover_rate == null
                          ? "换手率：当日成交量÷流通股本；当前源暂无，补全中"
                          : "换手率：当日成交量 ÷ 流通股本"
                      }
                    >
                      {row.turnover_rate == null
                        ? "—"
                        : `${fmtNum(row.turnover_rate)}%`}
                    </TD>
                    <TD
                      className="text-right font-num"
                      title={
                        unsupportedFields.has("pe") && row.pe == null
                          ? "市盈率(PE)：最新价÷每股收益(TTM)；当前源暂无，补全中"
                          : "市盈率(PE)：最新价 ÷ 每股收益(TTM)"
                      }
                    >
                      {fmtNum(row.pe)}
                    </TD>
                    <TD
                      className={[
                        "text-right font-num",
                        unsupportedFields.has("pb") && row.pb == null ? "text-muted/50" : "",
                      ].join(" ")}
                      title={
                        row.pb_note === "computed" || row.pb_label === "PB(computed)"
                          ? "市净率(PB·计算)：最新价 ÷ 每股净资产"
                          : unsupportedFields.has("pb") && row.pb == null
                            ? "市净率(PB)：最新价÷每股净资产；补充计算中"
                            : "市净率(PB)：最新价 ÷ 每股净资产"
                      }
                    >
                      {row.pb != null ? (
                        <>
                          {fmtNum(row.pb)}
                          {row.pb_note === "computed" || row.pb_label === "PB(computed)" ? (
                            <span className="ml-0.5 text-[10px] text-muted">*</span>
                          ) : null}
                        </>
                      ) : unsupportedFields.has("pb") ? (
                        "—"
                      ) : (
                        "—"
                      )}
                    </TD>
                    <TD
                      className="text-right font-num"
                      title={
                        unsupportedFields.has("total_market_cap") &&
                        row.total_market_cap_yi == null
                          ? "总市值：最新价×总股本；当前源暂无，补全中"
                          : "总市值：最新价 × 总股本（亿元）"
                      }
                    >
                      {fmtNum(row.total_market_cap_yi)}
                    </TD>
                    <TD
                      className={
                        unsupportedFields.has("industry") && !row.industry
                          ? "text-muted/50"
                          : undefined
                      }
                      title={
                        row.industry_note === "mapped"
                          ? "行业：非东财官方口径的映射补充"
                          : unsupportedFields.has("industry") && !row.industry
                            ? "所属行业；当前源暂无"
                            : "所属行业分类"
                      }
                    >
                      {row.industry
                        ? row.industry
                        : unsupportedFields.has("industry")
                          ? "—"
                          : "—"}
                    </TD>
                    <TD
                      onClick={(e) => e.stopPropagation()}
                      className="max-w-[180px]"
                    >
                      <div className="flex flex-wrap gap-1">
                        {(row.boards || []).slice(0, 4).map((b) => (
                          <span
                            key={b.id || b.name}
                            className="rounded border border-line bg-elevated px-1 py-0.5 text-[10px] text-muted"
                            title={`${BOARD_TYPE_LABEL[b.type] || b.type}: ${b.name}`}
                          >
                            {b.name}
                          </span>
                        ))}
                        {(row.boards || []).length > 4 ? (
                          <span className="text-[10px] text-muted">
                            +{(row.boards || []).length - 4}
                          </span>
                        ) : null}
                        {(row.boards || []).length === 0 ? (
                          <span className="text-[11px] text-muted">—</span>
                        ) : null}
                      </div>
                    </TD>
                    <TD
                      onClick={(e) => e.stopPropagation()}
                      className="max-w-[160px]"
                    >
                      <div className="flex flex-wrap items-center gap-1">
                        {(row.tags || []).slice(0, 4).map((t) => (
                          <button
                            key={t.id || t.name}
                            type="button"
                            title={`移除「${t.name}」`}
                            disabled={batchBusy}
                            className="inline-flex items-center gap-0.5 rounded px-1 py-0.5 text-[10px] text-ink hover:opacity-80 disabled:opacity-50"
                            style={{
                              backgroundColor: t.color ? `${t.color}33` : undefined,
                              border: `1px solid ${t.color || "var(--line, #ccc)"}`,
                            }}
                            onClick={() => void removeTagFromSymbols([row.symbol], t.name)}
                          >
                            {t.name}
                            <span className="text-muted">×</span>
                          </button>
                        ))}
                        {(row.tags || []).length > 4 ? (
                          <span className="text-[10px] text-muted">
                            +{(row.tags || []).length - 4}
                          </span>
                        ) : null}
                        <button
                          type="button"
                          className="rounded border border-dashed border-line px-1 text-[11px] text-accent hover:border-accent-dim"
                          title="打标签"
                          onClick={() => openTagPicker([row.symbol], "assign")}
                        >
                          +
                        </button>
                      </div>
                    </TD>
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
        </>
        )}
      </div>

      {pageTab === "screen" ? (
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
                setAgentPrompt("筛选换手率大于10%、量比大于2、市盈率(PE)小于40的放量上涨票")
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
      ) : null}

      <TagAssignPicker
        open={tagPicker != null}
        tags={tagOpts}
        mode={tagPicker?.mode ?? "assign"}
        busy={batchBusy}
        title={tagPicker?.mode === "remove" ? "移除标签" : "添加标签"}
        subtitle={
          tagPicker
            ? tagPicker.symbols.length === 1
              ? `标的 ${tagPicker.symbols[0]}`
              : `已选 ${tagPicker.symbols.length} 只`
            : undefined
        }
        onClose={() => {
          if (!batchBusy) setTagPicker(null);
        }}
        onAssign={async (tagName) => {
          if (!tagPicker) return;
          if (tagPicker.mode === "remove") {
            await removeTagFromSymbols(tagPicker.symbols, tagName);
          } else {
            await assignTagToSymbols(tagPicker.symbols, tagName);
          }
        }}
      />
    </div>
  );
}
