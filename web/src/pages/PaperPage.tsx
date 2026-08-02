import { useCallback, useEffect, useMemo, useState, type MouseEvent } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import {
  Badge,
  Button,
  DemoDataBanner,
  QuoteCell,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "../components/ui";
import {
  FEE_LABEL_ZH,
  buyCommission,
  commissionForNotional,
  positionPnlView,
  sellFees,
} from "../lib/tradingFees";
import { getChartTheme } from "../styles/tokens";
import { formatCnDate, formatCnDateTime } from "../lib/dataAsOf";
import { SignalReplayPanel } from "./paper/SignalReplayPanel";
import { CorrectionsPanel } from "./paper/CorrectionsPanel";
import { PositionCostCorrectionModal } from "./paper/PositionCostCorrectionModal";
import { CashCorrectionModal } from "./paper/CashCorrectionModal";

type Position = {
  id: string;
  symbol: string;
  name?: string | null;
  quantity: number;
  cost: number;
  sellable?: number;
  last?: number | null;
  notes?: string | null;
  pnl?: {
    diluted_cost?: number;
    buy_commission?: number;
    break_even_sell?: number;
    gross_pnl?: number | null;
    net_pnl?: number | null;
    sell_estimate?: { total?: number };
  };
};

type Account = {
  cash: number;
  initial_cash: number;
  market_value: number;
  total_assets: number;
  cumulative_pnl: number;
  cumulative_return: number;
};

type Trade = {
  id: string;
  symbol: string;
  side: string;
  price: number;
  quantity: number;
  amount: number;
  commission: number;
  tax: number;
  fee_total?: number;
  trade_time?: string | null;
  trade_date?: string | null;
  card_id?: string | null;
  note?: string | null;
};

type EquityPoint = {
  trade_date: string;
  cumulative_return: number;
  hs300_return?: number | null;
  total_assets?: number;
};

type SymHit = { symbol: string; name?: string | null; last?: number | null };

type TabId = "positions" | "trades" | "equity" | "decisions" | "corrections" | "auto" | "experiments" | "replay";

type DecisionDay = {
  date: string;
  summary?: string;
  risk_review?: { decision?: string; reason?: string };
  expert_summaries?: Record<string, string>;
  actions?: {
    side?: string;
    symbol?: string;
    quantity?: number | null;
    price?: number | null;
    rationale?: string;
    note?: string | null;
    status?: string;
    block_code?: string;
    block_reason?: string;
  }[];
};

function ExpertSummaryLine({ summaries }: { summaries?: Record<string, string> }) {
  const [open, setOpen] = useState(false);
  const entries = Object.entries(summaries || {}).filter(([, v]) => v);
  if (entries.length === 0) return null;
  if (!open) {
    return (
      <button type="button" className="mt-1 text-[11px] text-accent hover:underline" onClick={() => setOpen(true)}>
        专家摘要（{entries.length}）
      </button>
    );
  }
  return (
    <div className="mt-2 rounded-[6px] border border-line bg-elevated/40 px-2 py-1.5 text-[11px] text-muted">
      {entries.map(([k, v]) => (
        <p key={k} className="mt-0.5 first:mt-0">
          <span className="text-ink">{k}</span>: {v}
        </p>
      ))}
      <button type="button" className="mt-1 text-accent hover:underline" onClick={() => setOpen(false)}>
        收起
      </button>
    </div>
  );
}

function ExpandableRationale({ text, collapsedChars = 80 }: { text: string; collapsedChars?: number }) {
  const [open, setOpen] = useState(false);
  const raw = (text || "").trim() || "—";
  const needsToggle = raw.length > collapsedChars;
  const shown = !needsToggle || open ? raw : `${raw.slice(0, collapsedChars)}…`;
  return (
    <span className="text-[12px] text-ink">
      {shown}
      {needsToggle ? (
        <button
          type="button"
          className="ml-1 text-accent hover:underline"
          onClick={() => setOpen((v) => !v)}
        >
          {open ? "收起" : "展开"}
        </button>
      ) : null}
    </span>
  );
}

type AutoProgress = {
  current_return_pct?: number;
  target_return_pct?: number;
  return_progress?: number;
  time_progress?: number;
  days_remaining?: number;
  daily_return_needed_pct?: number | null;
  deadline?: string | null;
  enabled?: boolean;
};

type AutoConfig = {
  enabled?: boolean;
  target_return_pct?: number;
  deadline?: string | null;
  max_positions?: number;
  max_position_pct?: number;
  stop_loss_pct?: number;
  take_profit_pct?: number;
  max_daily_orders?: number;
  min_interval_minutes?: number;
  consult_enabled?: boolean;
  consult_top_n?: number;
  universe?: string;
  mechanical_top_k?: number;
  qty_pct_min?: number;
};

type AutoLog = {
  id: string;
  trade_date: string;
  decision?: { summary?: string; actions?: any[]; candidate_pool?: any; risk_review?: { decision?: string; reason?: string } };
  executed?: any[];
  blocked?: any[];
  holds?: any[];
  progress?: AutoProgress;
  meta?: { risk_review?: { decision?: string; reason?: string }; expert_consult?: { summaries?: Record<string, string> } };
};

type EquityCompare = {
  agent?: EquityPoint[];
  mechanical?: EquityPoint[];
  user?: EquityPoint[];
  accounts?: { id: string; name: string; items: EquityPoint[] }[];
  latest?: {
    agent_return?: number;
    mechanical_return?: number;
    user_return?: number;
    agent_alpha?: number;
  };
};

type PaperArchiveSummary = {
  id: string;
  generation: number;
  reason: string;
  final_total_assets?: number | null;
  trades_count: number;
  created_at?: string | null;
};

type PaperArchiveDetail = PaperArchiveSummary & {
  snapshot?: {
    positions?: { symbol: string; quantity: number; cost: number; notes?: string | null }[];
    trades?: Trade[];
    equity_curve?: EquityPoint[];
  };
  snapshot_counts?: Record<string, number>;
};

type PaperAccountId = "paper_user" | "paper_default" | "paper_mechanical";

const USER_ACCOUNT_ID: PaperAccountId = "paper_user";

const ACCOUNT_SWITCHER: { id: PaperAccountId; label: string }[] = [
  { id: "paper_user", label: "我的模拟盘" },
  { id: "paper_default", label: "Agent 模拟盘" },
  { id: "paper_mechanical", label: "机械基准" },
];

const ACCOUNT_FEATURE_TABS: Record<PaperAccountId, TabId[]> = {
  paper_user: ["positions", "trades", "equity", "decisions", "corrections"],
  paper_default: ["positions", "trades", "equity", "decisions", "auto", "corrections"],
  paper_mechanical: ["positions", "trades", "equity", "decisions", "corrections"],
};

const TAB_LABELS: Record<TabId, string> = {
  positions: "持仓",
  trades: "成交记录",
  equity: "收益曲线",
  decisions: "决策日志",
  corrections: "修正记录",
  auto: "自动交易",
  experiments: "实验对照",
  replay: "Agent 回测",
};

function ProgressBar({ value, label }: { value: number; label: string }) {
  const pct = Math.max(0, Math.min(100, value * 100));
  return (
    <div>
      <div className="mb-1 flex justify-between text-[11px] text-muted">
        <span>{label}</span>
        <span className="font-num">{pct.toFixed(0)}%</span>
      </div>
      <div className="h-2 overflow-hidden rounded-full bg-elevated">
        <div className="h-full rounded-full bg-accent" style={{ width: `${pct}%` }} />
      </div>
    </div>
  );
}

function fmt2(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

function fmtPct(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return `${(n * 100).toFixed(2)}%`;
}

function fmtSignedMoney(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${n.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function fmtSignedPct(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${(n * 100).toFixed(2)}%`;
}

function fmtPctPoints(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  const sign = n > 0 ? "+" : "";
  return `${sign}${(n * 100).toFixed(1)} pct`;
}

/** Axis/tooltip: keep enough digits when return is tiny (e.g. 0.02%). */
function fmtAxisPct(v: number): string {
  if (v == null || Number.isNaN(v)) return "—";
  const pct = v * 100;
  const abs = Math.abs(pct);
  const digits = abs > 0 && abs < 0.05 ? 3 : abs < 1 ? 2 : 1;
  return `${pct.toFixed(digits)}%`;
}

function pnlTone(n: number | null | undefined): string {
  if (n == null) return "text-muted";
  return n >= 0 ? "text-up" : "text-down";
}

export function PaperPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const [tab, setTab] = useState<TabId>(() =>
    location.pathname.endsWith("/replay") ? "replay" : "positions",
  );
  const [selectedAccountId, setSelectedAccountId] = useState<PaperAccountId>(USER_ACCOUNT_ID);
  const [accountList, setAccountList] = useState<
    { id: string; name?: string; cumulative_return?: number; generation?: number; initial_cash?: number }[]
  >([]);
  const [account, setAccount] = useState<Account | null>(null);
  const [positions, setPositions] = useState<Position[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [equity, setEquity] = useState<EquityPoint[]>([]);
  const [equityCompare, setEquityCompare] = useState<EquityCompare | null>(null);
  const [decisions, setDecisions] = useState<DecisionDay[]>([]);
  const [anyDemo, setAnyDemo] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // order panel
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [symbol, setSymbol] = useState("");
  const [symName, setSymName] = useState("");
  const [price, setPrice] = useState("");
  const [qty, setQty] = useState(100);
  const [orderNote, setOrderNote] = useState("");
  const [hits, setHits] = useState<SymHit[]>([]);
  const [showHits, setShowHits] = useState(false);
  const [autoCfg, setAutoCfg] = useState<AutoConfig>({});
  const [autoProgress, setAutoProgress] = useState<AutoProgress | null>(null);
  const [autoLogs, setAutoLogs] = useState<AutoLog[]>([]);
  const [experiments, setExperiments] = useState<any>(null);
  const [autoDraft, setAutoDraft] = useState<AutoConfig>({});
  const [autoSaving, setAutoSaving] = useState(false);
  const [costCorrectionPos, setCostCorrectionPos] = useState<Position | null>(null);
  const [cashCorrectionOpen, setCashCorrectionOpen] = useState(false);
  const [resetOpen, setResetOpen] = useState(false);
  const [resetInitialCash, setResetInitialCash] = useState("");
  const [resetReason, setResetReason] = useState("");
  const [resetConfirm, setResetConfirm] = useState("");
  const [resetBusy, setResetBusy] = useState(false);
  const [advancedResetOpen, setAdvancedResetOpen] = useState(false);
  const [singleResetAccount, setSingleResetAccount] = useState<PaperAccountId>("paper_default");
  const [singleResetConfirm, setSingleResetConfirm] = useState("");
  const [archivesOpen, setArchivesOpen] = useState(false);
  const [archives, setArchives] = useState<PaperArchiveSummary[]>([]);
  const [archiveDetail, setArchiveDetail] = useState<PaperArchiveDetail | null>(null);
  const [archiveLoading, setArchiveLoading] = useState(false);

  useEffect(() => {
    if (location.pathname.endsWith("/replay")) {
      setTab("replay");
    }
  }, [location.pathname]);

  const selectTab = useCallback(
    (id: TabId) => {
      setTab(id);
      if (id === "replay") {
        if (!location.pathname.endsWith("/replay")) {
          navigate("/paper/replay", { replace: true });
        }
      } else if (location.pathname.endsWith("/replay")) {
        navigate("/paper", { replace: true });
      }
    },
    [location.pathname, navigate],
  );

  const canManualTrade = selectedAccountId === USER_ACCOUNT_ID;
  const isAgentAccount = selectedAccountId === "paper_default";
  const isMechanicalAccount = selectedAccountId === "paper_mechanical";

  const refresh = useCallback(async () => {
    const aid = selectedAccountId;
    const q = `account_id=${encodeURIComponent(aid)}`;
    const [listRes, accRes, posRes, ordRes, eqRes, cmpRes, decRes, autoRes, logRes, expRes] =
      await Promise.all([
        fetch("/api/paper/accounts"),
        fetch(`/api/paper/account?${q}`),
        fetch(`/api/paper/positions?${q}`),
        fetch(`/api/paper/orders?days=180&${q}`),
        fetch(`/api/paper/equity?days=180&${q}`),
        fetch("/api/paper/equity/compare?days=180"),
        fetch(`/api/paper/decisions?days=60&${q}`),
        fetch("/api/paper/auto/config"),
        fetch("/api/paper/auto/logs?days=90"),
        fetch("/api/paper/auto/experiments"),
      ]);
    if (listRes.ok) {
      const ld = await listRes.json();
      setAccountList(
        (ld.items || []) as {
          id: string;
          name?: string;
          cumulative_return?: number;
          generation?: number;
          initial_cash?: number;
        }[],
      );
    }
    if (!accRes.ok) throw new Error(await accRes.text());
    if (!posRes.ok) throw new Error(await posRes.text());
    setAccount(await accRes.json());
    const posData = await posRes.json();
    setPositions((posData.items || []) as Position[]);
    if (ordRes.ok) {
      const od = await ordRes.json();
      setTrades((od.items || []) as Trade[]);
    }
    if (eqRes.ok) {
      const ed = await eqRes.json();
      setEquity((ed.items || []) as EquityPoint[]);
    }
    if (cmpRes.ok) {
      setEquityCompare(await cmpRes.json());
    }
    if (decRes.ok) {
      const dd = await decRes.json();
      setDecisions((dd.items || []) as DecisionDay[]);
    }
    if (autoRes.ok) {
      const ad = await autoRes.json();
      setAutoCfg(ad.value || {});
      setAutoDraft(ad.value || {});
      setAutoProgress(ad.progress || null);
    }
    if (logRes.ok) {
      const ld = await logRes.json();
      setAutoLogs((ld.items || []) as AutoLog[]);
    }
    if (expRes.ok) setExperiments(await expRes.json());
    const needQuote = ((posData.items || []) as Position[])
      .filter((p) => p.last == null)
      .map((p) => p.symbol);
    if (needQuote.length) {
      const qres = await fetch(`/api/quotes?symbols=${encodeURIComponent(needQuote.join(","))}`);
      if (qres.ok) {
        const data = await qres.json();
        setAnyDemo(Boolean(data.any_demo));
      }
    }
  }, [selectedAccountId]);

  const loadArchives = useCallback(async (accountId: PaperAccountId = selectedAccountId) => {
    setArchiveLoading(true);
    try {
      const res = await fetch(`/api/paper/accounts/${encodeURIComponent(accountId)}/archives`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setArchives((data.items || []) as PaperArchiveSummary[]);
    } finally {
      setArchiveLoading(false);
    }
  }, [selectedAccountId]);

  const openArchiveDetail = async (archiveId: string) => {
    setArchiveLoading(true);
    try {
      const res = await fetch(
        `/api/paper/accounts/${encodeURIComponent(selectedAccountId)}/archives/${encodeURIComponent(archiveId)}`,
      );
      if (!res.ok) throw new Error(await res.text());
      setArchiveDetail((await res.json()) as PaperArchiveDetail);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setArchiveLoading(false);
    }
  };

  const openResetModal = () => {
    const cur = accountList.find((a) => a.id === selectedAccountId);
    const init = cur?.initial_cash ?? account?.initial_cash ?? 10000;
    setResetInitialCash(String(init));
    setResetReason("");
    setResetConfirm("");
    setSingleResetConfirm("");
    setAdvancedResetOpen(false);
    setResetOpen(true);
  };

  const submitResetAll = async () => {
    const reason = resetReason.trim();
    if (!reason) {
      setError("请填写重置原因");
      return;
    }
    if (resetConfirm.trim() !== "RESET_ALL") {
      setError("请在确认框输入 RESET_ALL");
      return;
    }
    setResetBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { reason, confirm: "RESET_ALL" };
      const cash = Number(resetInitialCash);
      if (Number.isFinite(cash) && cash > 0) body.initial_cash = cash;
      const res = await fetch("/api/paper/accounts/reset_all", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = data?.detail;
        const msg =
          typeof detail === "object" && detail?.message
            ? String(detail.message)
            : typeof detail === "string"
              ? detail
              : res.statusText;
        throw new Error(msg);
      }
      setResetOpen(false);
      setArchiveDetail(null);
      await refresh();
      if (archivesOpen) await loadArchives();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setResetBusy(false);
    }
  };

  const submitSingleReset = async () => {
    const reason = resetReason.trim();
    if (!reason) {
      setError("请填写重置原因");
      return;
    }
    if (singleResetConfirm.trim() !== singleResetAccount) {
      setError(`请在确认框输入账户 id：${singleResetAccount}`);
      return;
    }
    setResetBusy(true);
    setError(null);
    try {
      const body: Record<string, unknown> = { reason, confirm: singleResetAccount };
      const cash = Number(resetInitialCash);
      if (Number.isFinite(cash) && cash > 0) body.initial_cash = cash;
      const res = await fetch(`/api/paper/accounts/${encodeURIComponent(singleResetAccount)}/reset`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = data?.detail;
        const msg =
          typeof detail === "object" && detail?.message
            ? String(detail.message)
            : typeof detail === "string"
              ? detail
              : res.statusText;
        throw new Error(msg);
      }
      setResetOpen(false);
      setArchiveDetail(null);
      await refresh();
      if (archivesOpen) await loadArchives(singleResetAccount);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setResetBusy(false);
    }
  };

  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
  }, [refresh]);

  useEffect(() => {
    const allowed = [...ACCOUNT_FEATURE_TABS[selectedAccountId], "experiments", "replay"];
    if (!allowed.includes(tab)) selectTab("positions");
  }, [selectedAccountId, tab, selectTab]);

  useEffect(() => {
    const q = symbol.trim();
    if (q.length < 1) {
      setHits([]);
      return;
    }
    const t = window.setTimeout(() => {
      void fetch(`/api/paper/symbols?q=${encodeURIComponent(q)}`)
        .then((r) => r.json())
        .then((d) => setHits((d.items || []) as SymHit[]))
        .catch(() => setHits([]));
    }, 200);
    return () => window.clearTimeout(t);
  }, [symbol]);

  const pickSymbol = (h: SymHit) => {
    setSymbol(h.symbol);
    setSymName(h.name || "");
    if (h.last != null && Number(h.last) > 0) setPrice(String(Number(h.last).toFixed(2)));
    setShowHits(false);
  };

  const loadQuoteForSymbol = async (sym: string) => {
    const code = sym.trim();
    if (!code) return;
    const r = await fetch(`/api/quotes?symbols=${encodeURIComponent(code)}`);
    if (!r.ok) return;
    const data = await r.json();
    const item = (data.items || [])[0];
    if (item?.last != null) setPrice(String(Number(item.last).toFixed(2)));
    if (item?.name) setSymName(String(item.name));
  };

  const saveAutoConfig = async (next: AutoConfig, confirmEnable = false) => {
    setAutoSaving(true);
    try {
      const res = await fetch("/api/paper/auto/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ...next, confirm_enable: confirmEnable }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(data?.detail || res.statusText);
      setAutoCfg(data.value || next);
      setAutoDraft(data.value || next);
      setAutoProgress(data.progress || null);
      await refresh();
    } finally {
      setAutoSaving(false);
    }
  };

  const toggleAuto = async () => {
    const turningOn = !autoDraft.enabled;
    if (turningOn) {
      const ok = window.confirm(
        "确认开启自动交易？将按目标收益与风控硬闸门在交易时段内周期性决策下单（间隔可调；默认关，可随时关闭）。",
      );
      if (!ok) return;
      await saveAutoConfig({ ...autoDraft, enabled: true }, true);
    } else {
      await saveAutoConfig({ ...autoDraft, enabled: false }, false);
    }
  };

  const feePreview = useMemo(() => {
    const p = Number(price) || 0;
    const q = Number(qty) || 0;
    if (p <= 0 || q <= 0) {
      return { commission: 0, tax: 0, total: 0, notional: 0, breakEven: null as number | null };
    }
    const notional = p * q;
    if (side === "buy") {
      const commission = buyCommission(p, q);
      return {
        commission,
        tax: 0,
        total: commission,
        notional,
        breakEven: null as number | null,
      };
    }
    const sell = sellFees(p, q);
    return {
      commission: sell.commission,
      tax: sell.stampTax,
      total: sell.total,
      notional,
      breakEven: null as number | null,
    };
  }, [price, qty, side]);

  const submitOrder = async () => {
    setError(null);
    setBusy(true);
    try {
      const body: Record<string, unknown> = {
        symbol: symbol.trim(),
        side,
        quantity: qty,
        account_id: USER_ACCOUNT_ID,
      };
      const p = Number(price);
      if (p > 0) body.price = p;
      const note = orderNote.trim().slice(0, 200);
      if (note) body.note = note;
      const res = await fetch("/api/paper/orders", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        const detail = data?.detail;
        const msg =
          typeof detail === "object" && detail?.message
            ? String(detail.message)
            : typeof detail === "string"
              ? detail
              : res.statusText;
        throw new Error(msg);
      }
      setOrderNote("");
      setSelectedAccountId(USER_ACCOUNT_ID);
      await refresh();
      setTab("decisions");
    } finally {
      setBusy(false);
    }
  };

  const openSell = (p: Position, e: MouseEvent) => {
    e.stopPropagation();
    setSide("sell");
    setSymbol(p.symbol);
    setSymName(p.name || "");
    setQty(Math.max(100, Math.floor(Number(p.sellable ?? p.quantity) / 100) * 100) || 100);
    if (p.last != null) setPrice(String(Number(p.last).toFixed(2)));
    else void loadQuoteForSymbol(p.symbol);
    window.scrollTo({ top: 0, behavior: "smooth" });
  };

  const rows = useMemo(() => {
    return positions.map((p) => {
      const last = p.last != null ? Number(p.last) : null;
      const view = positionPnlView(p.cost, p.quantity, last);
      const mv = last != null ? last * p.quantity : null;
      const sellable = Number(p.sellable ?? 0);
      return { p, last, view, mv, sellable };
    });
  }, [positions]);

  const equityOption = useMemo(() => {
    const theme = getChartTheme();
    const agent = equityCompare?.agent || [];
    const mech = equityCompare?.mechanical || [];
    const user = equityCompare?.user || [];
    // Per-account tab: show selected account curve; equity tab uses compare when available
    const focus = equity.length ? equity : [];
    const dateSet = new Set<string>();
    focus.forEach((e) => dateSet.add(e.trade_date));
    agent.forEach((e) => dateSet.add(e.trade_date));
    mech.forEach((e) => dateSet.add(e.trade_date));
    user.forEach((e) => dateSet.add(e.trade_date));
    const dates = Array.from(dateSet).sort();
    const agentMap = Object.fromEntries(agent.map((e) => [e.trade_date, e]));
    const mechMap = Object.fromEntries(mech.map((e) => [e.trade_date, e]));
    const userMap = Object.fromEntries(user.map((e) => [e.trade_date, e]));
    const focusMap = Object.fromEntries(focus.map((e) => [e.trade_date, e]));
    const seriesVals = [
      ...dates.map((d) => focusMap[d]?.cumulative_return),
      ...dates.map((d) => userMap[d]?.cumulative_return),
      ...dates.map((d) => agentMap[d]?.cumulative_return),
      ...dates.map((d) => mechMap[d]?.cumulative_return),
      ...dates.map(
        (d) =>
          focusMap[d]?.hs300_return ??
          agentMap[d]?.hs300_return ??
          mechMap[d]?.hs300_return ??
          userMap[d]?.hs300_return,
      ),
    ].filter((v): v is number => typeof v === "number" && !Number.isNaN(v));
    const lo = seriesVals.length ? Math.min(0, ...seriesVals) : 0;
    const hi = seriesVals.length ? Math.max(0, ...seriesVals) : 0;
    const pad = Math.max((hi - lo) * 0.15, 0.0005);
    const legend = ["我的模拟盘", "Agent", "机械基准", "沪深300"];
    return {
      backgroundColor: theme.backgroundColor,
      color: theme.color,
      tooltip: {
        trigger: "axis",
        ...theme.tooltip,
        valueFormatter: (val: unknown) =>
          val == null || val === "" ? "—" : fmtAxisPct(Number(val)),
      },
      legend: {
        data: legend,
        textStyle: theme.legend?.textStyle,
      },
      grid: { left: 56, right: 24, top: 36, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: "#8A8378" },
      },
      yAxis: {
        type: "value",
        scale: true,
        min: lo - pad,
        max: hi + pad,
        axisLabel: {
          color: "#8A8378",
          formatter: (v: number) => fmtAxisPct(v),
        },
        splitLine: { lineStyle: { color: "#2E2A23" } },
      },
      series: [
        {
          name: "我的模拟盘",
          type: "line",
          data: dates.map((d) => userMap[d]?.cumulative_return ?? null),
          showSymbol: dates.length <= 2,
          lineStyle: { width: 2 },
        },
        {
          name: "Agent",
          type: "line",
          data: dates.map((d) => agentMap[d]?.cumulative_return ?? null),
          showSymbol: dates.length <= 2,
          lineStyle: { width: 2 },
        },
        {
          name: "机械基准",
          type: "line",
          data: dates.map((d) => mechMap[d]?.cumulative_return ?? null),
          showSymbol: dates.length <= 2,
          lineStyle: { width: 2 },
        },
        {
          name: "沪深300",
          type: "line",
          data: dates.map(
            (d) =>
              agentMap[d]?.hs300_return ??
              mechMap[d]?.hs300_return ??
              userMap[d]?.hs300_return ??
              null,
          ),
          showSymbol: false,
          lineStyle: { width: 1.5, type: "dashed" },
        },
      ],
    };
  }, [equity, equityCompare]);

  const mechRet =
    accountList.find((a) => a.id === "paper_mechanical")?.cumulative_return ??
    equityCompare?.latest?.mechanical_return ??
    null;
  const currentRet = account?.cumulative_return ?? null;
  const vsMech =
    isMechanicalAccount
      ? null
      : mechRet == null || currentRet == null
        ? null
        : currentRet - mechRet;
  const vsMechLabel = isAgentAccount ? "Agent 增值（vs 机械）" : "增值（vs 机械）";
  const vsMechValue = isMechanicalAccount ? "基准" : fmtPctPoints(vsMech);
  const visibleTabs: TabId[] = [...ACCOUNT_FEATURE_TABS[selectedAccountId], "experiments", "replay"];

  return (
    <div className="w-full space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">模拟盘</h1>
          <p className="mt-1 text-[13px] text-muted">
            完整交易闭环：下单 · 资金 · 成交 · 收益曲线。费用口径：{FEE_LABEL_ZH}。
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button variant="secondary" size="sm" onClick={openResetModal}>
            重新模拟
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => void refresh().catch((e: Error) => setError(e.message))}
          >
            刷新
          </Button>
        </div>
      </div>

      {/* 账户切换 */}
      {tab !== "replay" ? (
      <>
      <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1">
        {ACCOUNT_SWITCHER.map((a) => {
          const fromApi = accountList.find((x) => x.id === a.id);
          const label = fromApi?.name || a.label;
          const gen = fromApi?.generation ?? 1;
          const active = selectedAccountId === a.id;
          return (
            <button
              key={a.id}
              type="button"
              className={[
                "rounded-[6px] px-3 py-1.5 text-[12px]",
                active ? "bg-accent/20 text-accent" : "text-muted hover:bg-elevated",
              ].join(" ")}
              onClick={() => setSelectedAccountId(a.id)}
            >
              {label}
              {gen > 1 ? (
                <span className="ml-1 rounded-[4px] bg-elevated px-1 py-0.5 text-[10px] text-muted">
                  第 {gen} 代
                </span>
              ) : null}
            </button>
          );
        })}
      </div>

      <div className="rounded-[8px] border border-line bg-panel px-4 py-3">
        <button
          type="button"
          className="flex w-full items-center justify-between text-left text-[13px] font-medium text-ink"
          onClick={() => {
            const next = !archivesOpen;
            setArchivesOpen(next);
            if (next) void loadArchives().catch((e: Error) => setError(e.message));
          }}
        >
          <span>历史世代</span>
          <span className="text-[11px] text-muted">{archivesOpen ? "收起" : "展开"}</span>
        </button>
        {archivesOpen ? (
          <div className="mt-3 space-y-2">
            {archiveLoading && archives.length === 0 ? (
              <p className="text-[12px] text-muted">加载中…</p>
            ) : archives.length === 0 ? (
              <p className="text-[12px] text-muted">暂无归档世代（重置后会在此保留快照）</p>
            ) : (
              archives.map((ar) => (
                <div key={ar.id} className="rounded-[6px] border border-line bg-elevated/30 px-3 py-2">
                  <button
                    type="button"
                    className="flex w-full flex-wrap items-center justify-between gap-2 text-left"
                    onClick={() => void openArchiveDetail(ar.id)}
                  >
                    <span className="text-[12px] text-ink">
                      第 {ar.generation} 代 · 终止总资产 {fmt2(ar.final_total_assets)} · 成交{" "}
                      {ar.trades_count} 笔
                    </span>
                    <span className="text-[11px] text-muted">
                      {ar.created_at ? formatCnDateTime(ar.created_at) : "—"}
                    </span>
                  </button>
                  <p className="mt-1 text-[11px] text-muted">{ar.reason}</p>
                  {archiveDetail?.id === ar.id ? (
                    <div className="mt-3 space-y-3 border-t border-line pt-3">
                      <p className="text-[11px] text-muted">
                        终态持仓 {archiveDetail.snapshot?.positions?.length ?? 0} · 权益点{" "}
                        {archiveDetail.snapshot?.equity_curve?.length ?? 0}
                      </p>
                      {(archiveDetail.snapshot?.positions || []).length > 0 ? (
                        <Table>
                          <THead>
                            <TR>
                              <TH>代码</TH>
                              <TH className="text-right">数量</TH>
                              <TH className="text-right">成本</TH>
                            </TR>
                          </THead>
                          <TBody>
                            {(archiveDetail.snapshot?.positions || []).map((p) => (
                              <TR key={p.symbol}>
                                <TD className="font-num">{p.symbol}</TD>
                                <TD className="text-right font-num">{p.quantity}</TD>
                                <TD className="text-right font-num">{fmt2(p.cost)}</TD>
                              </TR>
                            ))}
                          </TBody>
                        </Table>
                      ) : null}
                      {(archiveDetail.snapshot?.trades || []).length > 0 ? (
                        <div className="max-h-48 overflow-y-auto">
                          <Table>
                            <THead>
                              <TR>
                                <TH>日期</TH>
                                <TH>方向</TH>
                                <TH>代码</TH>
                                <TH className="text-right">价格</TH>
                                <TH className="text-right">数量</TH>
                              </TR>
                            </THead>
                            <TBody>
                              {(archiveDetail.snapshot?.trades || []).slice(0, 50).map((t) => (
                                <TR key={t.id}>
                                  <TD>{t.trade_date || "—"}</TD>
                                  <TD>{t.side}</TD>
                                  <TD className="font-num">{t.symbol}</TD>
                                  <TD className="text-right font-num">{fmt2(t.price)}</TD>
                                  <TD className="text-right font-num">{t.quantity}</TD>
                                </TR>
                              ))}
                            </TBody>
                          </Table>
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ))
            )}
          </div>
        ) : null}
      </div>

      {anyDemo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      {/* 五项统计卡 */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-5">
        {[
          {
            label: "现金",
            value: fmt2(account?.cash),
            tone: "text-ink",
            action: (
              <button
                type="button"
                className="mt-1 text-[11px] text-accent hover:underline"
                onClick={() => setCashCorrectionOpen(true)}
              >
                修正现金
              </button>
            ),
          },
          { label: "持仓市值", value: fmt2(account?.market_value), tone: "text-ink", action: null },
          { label: "总资产", value: fmt2(account?.total_assets), tone: "text-ink", action: null },
          {
            label: "累计收益（净）",
            value: `${fmtSignedMoney(account?.cumulative_pnl)}（${fmtSignedPct(account?.cumulative_return)}）`,
            tone: pnlTone(account?.cumulative_pnl),
            action: null,
          },
          {
            label: vsMechLabel,
            value: vsMechValue,
            tone: isMechanicalAccount ? "text-muted" : pnlTone(vsMech),
            action: null,
          },
        ].map((c) => (
          <div key={c.label} className="rounded-[8px] border border-line bg-panel px-4 py-3">
            <p className="text-[11px] text-muted">{c.label}</p>
            <p className={["mt-1 font-num text-[18px] font-semibold", c.tone].join(" ")}>{c.value}</p>
            {c.action}
          </div>
        ))}
      </div>

      {/* 机械规则说明卡 */}
      {isMechanicalAccount ? (
        <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
          <h2 className="text-[14px] font-medium text-ink">规则说明</h2>
          <p className="mt-2 text-[13px] text-ink">策略：等权 Top-K 再平衡基准</p>
          <ul className="mt-2 list-disc space-y-1 pl-5 text-[12px] text-muted">
            <li>从候选池等权买入 Top-K</li>
            <li>每个交易日再平衡；超仓修剪</li>
            <li>全程无 LLM、无人工干预</li>
          </ul>
          <p className="mt-2 text-[12px] text-muted">
            用途：作为基准线，衡量 Agent 与人工决策相对死规则的超额收益。
            {autoDraft.mechanical_top_k != null
              ? ` 当前配置 Top-K = ${autoDraft.mechanical_top_k}。`
              : ""}
          </p>
        </div>
      ) : null}

      {/* 目标进度 + 自动交易设置：仅 Agent 账户的「自动交易」Tab 内展示 */}

      {/* 下单面板：仅「我的模拟盘」可手工交易；下单永远落到 paper_user */}
      {canManualTrade ? (
      <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <div>
            <h2 className="text-[14px] font-medium text-ink">下单</h2>
            <p className="mt-0.5 text-[11px] text-muted">
              {side === "buy" ? "将买入到：我的模拟盘" : "将卖出：我的模拟盘持仓"}
            </p>
          </div>
          <div className="flex rounded-[6px] border border-line p-0.5">
            <button
              type="button"
              className={[
                "rounded-[4px] px-3 py-1 text-[12px]",
                side === "buy" ? "bg-up/20 text-up" : "text-muted",
              ].join(" ")}
              onClick={() => setSide("buy")}
            >
              买入
            </button>
            <button
              type="button"
              className={[
                "rounded-[4px] px-3 py-1 text-[12px]",
                side === "sell" ? "bg-down/20 text-down" : "text-muted",
              ].join(" ")}
              onClick={() => setSide("sell")}
            >
              卖出
            </button>
          </div>
        </div>
        <div className="grid gap-3 md:grid-cols-4">
          <label className="relative block text-[12px] text-muted">
            代码
            <input
              className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
              value={symbol}
              onChange={(e) => {
                setSymbol(e.target.value);
                setShowHits(true);
              }}
              onFocus={() => setShowHits(true)}
              onBlur={() => {
                window.setTimeout(() => setShowHits(false), 150);
                void loadQuoteForSymbol(symbol);
              }}
              placeholder="300750"
            />
            {symName ? <span className="mt-0.5 block text-[11px] text-muted">{symName}</span> : null}
            {showHits && hits.length > 0 ? (
              <ul className="absolute z-20 mt-1 max-h-48 w-full overflow-auto rounded-[6px] border border-line bg-panel shadow-lg">
                {hits.map((h) => (
                  <li key={h.symbol}>
                    <button
                      type="button"
                      className="flex w-full items-center justify-between px-3 py-2 text-left text-[12px] hover:bg-elevated"
                      onMouseDown={() => pickSymbol(h)}
                    >
                      <span className="font-num text-accent">{h.symbol}</span>
                      <span className="text-muted">{h.name || ""}</span>
                    </button>
                  </li>
                ))}
              </ul>
            ) : null}
          </label>
          <label className="block text-[12px] text-muted">
            价格
            <input
              type="number"
              step="0.01"
              className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
              value={price}
              onChange={(e) => setPrice(e.target.value)}
              placeholder="最新价"
            />
          </label>
          <label className="block text-[12px] text-muted">
            数量（手×100）
            <div className="mt-1 flex items-center gap-1">
              <Button
                variant="secondary"
                size="sm"
                type="button"
                onClick={() => setQty((q) => Math.max(100, q - 100))}
              >
                −100
              </Button>
              <input
                type="number"
                step="100"
                className="w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
                value={qty}
                onChange={(e) => setQty(Math.max(0, Math.round(Number(e.target.value) || 0)))}
              />
              <Button
                variant="secondary"
                size="sm"
                type="button"
                onClick={() => setQty((q) => q + 100)}
              >
                +100
              </Button>
            </div>
          </label>
          <div className="flex flex-col justify-end gap-2">
            <p className="text-[11px] text-muted">
              佣金 {fmt2(feePreview.commission)}
              {side === "sell" ? ` · 印花税 ${fmt2(feePreview.tax)}` : ""} · 费用合计{" "}
              {fmt2(feePreview.total)}
              {side === "buy"
                ? ` · 扣款 ${fmt2(feePreview.notional + feePreview.total)}`
                : ` · 回款 ${fmt2(feePreview.notional - feePreview.total)}`}
            </p>
            <Button
              size="sm"
              disabled={busy || !symbol.trim() || qty < 100}
              onClick={() => void submitOrder().catch((e: Error) => setError(e.message))}
            >
              {busy ? "提交中…" : `确认${side === "buy" ? "买入" : "卖出"}`}
            </Button>
          </div>
        </div>
        <label className="mt-3 block text-[12px] text-muted">
          理由（可选，复盘用）
          <input
            className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 text-[13px] text-ink"
            maxLength={200}
            value={orderNote}
            onChange={(e) => setOrderNote(e.target.value)}
            placeholder="例如：突破前高、跟踪资金流入"
          />
        </label>
        {side === "buy" && Number(price) > 0 && qty > 0 ? (
          <p className="mt-2 text-[11px] text-muted">
            买入佣金最低 5 元；试算佣金 {fmt2(commissionForNotional(Number(price) * qty))}
          </p>
        ) : null}
      </div>
      ) : null}
      </>
      ) : null}

      {/* tabs */}
      <div className="flex gap-2 border-b border-line pb-2">
        {visibleTabs.map((id) => (
          <button
            key={id}
            type="button"
            className={[
              "rounded-[6px] px-3 py-1.5 text-[13px]",
              tab === id ? "bg-accent-dim/40 text-accent" : "text-muted hover:text-ink",
            ].join(" ")}
            onClick={() => selectTab(id)}
          >
            {TAB_LABELS[id]}
          </button>
        ))}
      </div>

      {tab === "replay" ? <SignalReplayPanel onError={(e) => setError(e)} /> : null}

      {tab === "positions" ? (
        positions.length === 0 ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            暂无持仓。在上方下单面板买入。
          </p>
        ) : (
          <div className="overflow-x-auto rounded-[8px] border border-line bg-panel p-2">
            <Table>
              <THead>
                <TR>
                  <TH>代码</TH>
                  <TH>名称</TH>
                  <TH className="text-right">数量 / 可卖</TH>
                  <TH className="text-right">成本价</TH>
                  <TH className="text-right">现价</TH>
                  <TH className="text-right">市值</TH>
                  <TH className="text-right">浮盈</TH>
                  <TH className="text-right">操作</TH>
                </TR>
              </THead>
              <TBody>
                {rows.map(({ p, view, mv, sellable, last }) => (
                  <TR
                    key={p.id}
                    className={[
                      "cursor-pointer hover:bg-elevated/40",
                      view.warnGrossNet ? "bg-warn/10" : "",
                    ].join(" ")}
                    onClick={() => navigate(`/stock/${encodeURIComponent(p.symbol)}`)}
                  >
                    <TD className="font-num text-accent">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span>{p.symbol}</span>
                        {view.warnGrossNet ? (
                          <Badge tone="warn" title="毛浮盈为正但净浮盈为负">
                            毛正净负
                          </Badge>
                        ) : null}
                      </div>
                    </TD>
                    <TD>{p.name || "—"}</TD>
                    <TD className="text-right font-num">
                      <p>{p.quantity}</p>
                      <p className="text-[11px] text-muted">可卖 {sellable}</p>
                    </TD>
                    <TD className="text-right">
                      <p className="font-num text-[12px] text-ink">买入 {fmt2(view.buyPrice)}</p>
                      <p className="font-num text-[11px] text-muted">摊薄 {fmt2(view.dilutedCost)}</p>
                    </TD>
                    <TD>
                      <QuoteCell last={last} changePct={undefined} dataAsOf={undefined} />
                    </TD>
                    <TD className="text-right font-num">{fmt2(mv)}</TD>
                    <TD className="text-right">
                      <p className={["font-num text-[12px]", pnlTone(view.grossPnl)].join(" ")}>
                        毛 {fmt2(view.grossPnl)}
                      </p>
                      <p className={["font-num text-[12px] font-semibold", pnlTone(view.netPnl)].join(" ")}>
                        净 {fmt2(view.netPnl)}
                      </p>
                    </TD>
                    <TD className="text-right">
                      <div className="flex flex-col items-end gap-1">
                        <Button
                          variant="secondary"
                          size="sm"
                          onClick={(e) => {
                            e.stopPropagation();
                            setCostCorrectionPos(p);
                          }}
                        >
                          修正成本
                        </Button>
                        <Button
                          variant="secondary"
                          size="sm"
                          disabled={!canManualTrade || sellable <= 0}
                          title={
                            !canManualTrade
                              ? "请切换到「我的模拟盘」后卖出"
                              : sellable <= 0
                                ? "T+1，次日可卖"
                                : "卖出"
                          }
                          onClick={(e) => openSell(p, e)}
                        >
                          卖出
                        </Button>
                      </div>
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )
      ) : null}

      {tab === "trades" ? (
        trades.length === 0 ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            暂无成交记录。
          </p>
        ) : (
          <div className="overflow-x-auto rounded-[8px] border border-line bg-panel p-2">
            <Table>
              <THead>
                <TR>
                  <TH>时间</TH>
                  <TH>代码</TH>
                  <TH>方向</TH>
                  <TH className="text-right">价</TH>
                  <TH className="text-right">量</TH>
                  <TH className="text-right">费用</TH>
                  <TH>理由</TH>
                  <TH>关联卡片</TH>
                </TR>
              </THead>
              <TBody>
                {trades.map((t) => (
                  <TR key={t.id}>
                    <TD className="font-num text-[12px] text-muted">
                      {formatCnDateTime(t.trade_time || t.trade_date)}
                    </TD>
                    <TD className="font-num text-accent">{t.symbol}</TD>
                    <TD>
                      <Badge tone={t.side === "buy" ? "warn" : "info"}>
                        {t.side === "buy" ? "买入" : "卖出"}
                      </Badge>
                    </TD>
                    <TD className="text-right font-num">{fmt2(t.price)}</TD>
                    <TD className="text-right font-num">{t.quantity}</TD>
                    <TD className="text-right font-num text-[12px]">
                      {fmt2(t.fee_total ?? t.commission + t.tax)}
                      <span className="ml-1 text-[11px] text-muted">
                        (佣{fmt2(t.commission)}
                        {t.tax ? `+税${fmt2(t.tax)}` : ""})
                      </span>
                    </TD>
                    <TD className="max-w-[200px] truncate text-[12px] text-muted" title={t.note || ""}>
                      {t.note?.trim() || "—"}
                    </TD>
                    <TD className="font-num text-[11px] text-muted">
                      {t.card_id ? t.card_id.slice(0, 8) : "—"}
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        )
      ) : null}

      {tab === "corrections" ? <CorrectionsPanel accountId={selectedAccountId} /> : null}

      {tab === "equity" ? (
        equity.length === 0 ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            暂无日终快照。收盘后 15:45 结算任务会写入；也可调用 POST /api/paper/settle。
          </p>
        ) : (
          <div className="rounded-[8px] border border-line bg-panel p-3">
            <ReactECharts option={equityOption} style={{ height: 280 }} opts={{ renderer: "canvas" }} />
          </div>
        )
      ) : null}

      {tab === "decisions" ? (
        decisions.length === 0 ? (
          <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
            {selectedAccountId === "paper_user"
              ? "还没有手工交易，下单时填写的理由会出现在这里"
              : selectedAccountId === "paper_default"
                ? "暂无自动交易决策日志"
                : "暂无再平衡记录"}
          </p>
        ) : (
          <div className="space-y-3">
            {decisions.map((day) => (
              <article key={day.date} className="rounded-[8px] border border-line bg-panel px-4 py-3">
                <div className="flex flex-wrap items-baseline justify-between gap-2">
                  <h3 className="font-num text-[13px] text-accent">{day.date}</h3>
                  <div className="flex flex-wrap items-center gap-2">
                    {day.risk_review?.decision === "veto" ? (
                      <Badge tone="up" title={day.risk_review.reason || "风控否决"}>
                        风控否决
                      </Badge>
                    ) : null}
                    <p className="text-[12px] text-muted">{day.summary || "—"}</p>
                  </div>
                </div>
                <ExpertSummaryLine summaries={day.expert_summaries} />
                <ul className="mt-2 space-y-2 text-[12px] text-ink">
                  {(day.actions || []).map((a, i) => {
                    const blocked = a.status === "blocked";
                    return (
                      <li key={i} className="leading-relaxed">
                        <span className="font-num">
                          {a.side} {a.symbol || ""}
                          {a.quantity != null ? ` ×${a.quantity}` : ""}
                          {a.price != null ? ` @${a.price}` : ""}
                        </span>
                        {blocked ? (
                          <Badge tone="up" title={a.block_reason || a.block_code || "拒绝"}>
                            {" "}
                            {a.block_code || "blocked"}
                          </Badge>
                        ) : null}
                        {" · "}
                        <ExpandableRationale
                          text={
                            blocked
                              ? [a.block_reason, a.rationale].filter(Boolean).join("；") || "—"
                              : a.rationale || "—"
                          }
                        />
                      </li>
                    );
                  })}
                </ul>
              </article>
            ))}
          </div>
        )
      ) : null}

      {tab === "auto" && isAgentAccount ? (
        <div className="space-y-4">
          {autoProgress ? (
            <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
              <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-[14px] font-medium text-ink">自动交易 · 目标进度</h2>
                <Badge tone={autoCfg.enabled ? "fresh" : "warn"}>
                  {autoCfg.enabled ? "已开启" : "已关闭"}
                </Badge>
              </div>
              <div className="grid gap-3 md:grid-cols-3">
                <ProgressBar
                  label={`收益 ${fmt2(autoProgress.current_return_pct)}% / 目标 ${fmt2(autoProgress.target_return_pct)}%`}
                  value={Number(autoProgress.return_progress) || 0}
                />
                <ProgressBar label="时间进度" value={Number(autoProgress.time_progress) || 0} />
                <div className="text-[12px] text-muted">
                  <p>
                    剩余 <span className="font-num text-ink">{autoProgress.days_remaining ?? "—"}</span>{" "}
                    天
                    {autoProgress.deadline ? ` · 截止 ${autoProgress.deadline}` : ""}
                  </p>
                  <p className="mt-1">
                    预计需日均{" "}
                    <span className="font-num text-ink">
                      {autoProgress.daily_return_needed_pct != null
                        ? `${fmt2(autoProgress.daily_return_needed_pct)}%`
                        : "—"}
                    </span>{" "}
                    达标
                  </p>
                </div>
              </div>
            </div>
          ) : null}

          <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
            <div className="mb-3 flex items-center justify-between gap-2">
              <h2 className="text-[14px] font-medium text-ink">自动交易设置</h2>
              <Button
                size="sm"
                variant="secondary"
                disabled={autoSaving}
                onClick={() => void toggleAuto().catch((e: Error) => setError(e.message))}
              >
                {autoDraft.enabled ? "关闭自动交易" : "开启自动交易"}
              </Button>
            </div>
            <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
              {(
                [
                  ["target_return_pct", "目标收益 %", "number"],
                  ["deadline", "期限 YYYY-MM-DD", "date"],
                  ["max_positions", "最大持仓数", "number"],
                  ["max_position_pct", "单票仓位 %", "number"],
                  ["stop_loss_pct", "止损 %", "number"],
                  ["take_profit_pct", "止盈 %", "number"],
                  ["max_daily_orders", "日订单上限（0 = 不限）", "number"],
                  ["min_interval_minutes", "自动决策最小间隔（分钟，0 = 每次触发都运行）", "number"],
                  ["consult_top_n", "专家会诊 Top-N（3-10）", "number"],
                  ["mechanical_top_k", "机械基准 Top-K", "number"],
                  ["qty_pct_min", "下单比例下限 %", "number"],
                ] as const
              ).map(([key, label, typ]) => (
                <label key={key} className="block text-[12px] text-muted">
                  {label}
                  <input
                    type={typ}
                    className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
                    value={(autoDraft as any)[key] ?? ""}
                    onChange={(e) =>
                      setAutoDraft((d) => ({
                        ...d,
                        [key]:
                          typ === "number"
                            ? e.target.value === ""
                              ? undefined
                              : Number(e.target.value)
                            : e.target.value,
                      }))
                    }
                  />
                </label>
              ))}
              <label className="flex items-center gap-2 self-end pb-2 text-[12px] text-muted">
                <input
                  type="checkbox"
                  className="rounded border-line"
                  checked={Boolean(autoDraft.consult_enabled ?? true)}
                  onChange={(e) =>
                    setAutoDraft((d) => ({
                      ...d,
                      consult_enabled: e.target.checked,
                    }))
                  }
                />
                启用专家会诊（关闭后决策 prompt 显示「会诊已关闭」）
              </label>
            </div>
            <div className="mt-3 flex gap-2">
              <Button
                size="sm"
                disabled={autoSaving}
                onClick={() =>
                  void saveAutoConfig({ ...autoDraft, enabled: Boolean(autoCfg.enabled) }).catch(
                    (e: Error) => setError(e.message),
                  )
                }
              >
                保存设置
              </Button>
              <p className="self-center text-[11px] text-muted">
                风控在代码层强制；交易时段内按间隔周期性执行。宇宙：{autoDraft.universe || "全A非ST"}
              </p>
            </div>
          </div>

          {autoLogs.length === 0 ? (
            <p className="rounded-[8px] border border-line bg-panel py-8 text-center text-[13px] text-muted">
              暂无自动交易运行日志。开启后交易时段内按间隔写入；完整决策见「决策日志」Tab。
            </p>
          ) : (
            <div className="space-y-3">
              {autoLogs.map((log) => {
                const risk =
                  log.meta?.risk_review ||
                  (log.decision?.risk_review as { decision?: string; reason?: string } | undefined);
                const expertSummaries = log.meta?.expert_consult?.summaries;
                return (
                  <article key={log.id} className="rounded-[8px] border border-line bg-panel px-4 py-3">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                      <h3 className="font-num text-[13px] text-accent">{log.trade_date}</h3>
                      <div className="flex flex-wrap items-center gap-2">
                        {risk?.decision === "veto" ? (
                          <Badge tone="up" title={risk.reason || "风控否决"}>
                            风控否决
                          </Badge>
                        ) : null}
                        <p className="text-[12px] text-muted">{log.decision?.summary || "—"}</p>
                      </div>
                    </div>
                    <ExpertSummaryLine summaries={expertSummaries} />
                    {(log.executed || []).length > 0 ? (
                      <ul className="mt-2 space-y-1 text-[12px] text-ink">
                        {(log.executed || []).map((e: any, i: number) => (
                          <li key={i}>
                            {e.side} {e.symbol} ×{e.quantity} @{e.price}
                            {e.pool_override ? (
                              <Badge tone="warn" title="池外覆盖买入">
                                {" "}
                                池外
                              </Badge>
                            ) : null}{" "}
                            · <ExpandableRationale text={e.rationale || "—"} />
                            {e.card_id ? (
                              <>
                                {" "}
                                ·{" "}
                                <Link className="text-accent" to={`/memory?card=${e.card_id}`}>
                                  卡片 {String(e.card_id).slice(0, 8)}
                                </Link>
                              </>
                            ) : null}
                          </li>
                        ))}
                      </ul>
                    ) : null}
                    {(log.blocked || []).length > 0 ? (
                      <div className="mt-2 rounded-[6px] border border-warn/40 bg-warn/10 px-3 py-2 text-[12px]">
                        <p className="text-warn">风控拦截</p>
                        <ul className="mt-1 space-y-1 text-muted">
                          {(log.blocked || []).map((b: any, i: number) => (
                            <li key={i}>
                              {b.side} {b.symbol}
                              {b.code ? (
                                <Badge tone="up" title={b.reason}>
                                  {" "}
                                  {b.code}
                                </Badge>
                              ) : null}
                              ：{b.reason}
                              {b.rationale ? (
                                <>
                                  {" "}
                                  · <ExpandableRationale text={b.rationale} collapsedChars={60} />
                                </>
                              ) : null}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </article>
                );
              })}
            </div>
          )}
        </div>
      ) : null}

      {tab === "experiments" ? (
        <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
          <h3 className="text-[14px] font-medium text-ink">目标达成统计</h3>
          <div className="mt-3 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
            <div>
              <p className="text-[11px] text-muted">历史轮次</p>
              <p className="font-num text-[18px] text-ink">{experiments?.count ?? 0}</p>
            </div>
            <div>
              <p className="text-[11px] text-muted">达成率</p>
              <p className="font-num text-[18px] text-ink">
                {experiments?.hit_rate != null ? fmtPct(experiments.hit_rate) : "—"}
              </p>
            </div>
            <div>
              <p className="text-[11px] text-muted">平均收益</p>
              <p className={["font-num text-[18px]", pnlTone(experiments?.avg_return)].join(" ")}>
                {experiments?.avg_return != null ? fmtPct(experiments.avg_return) : "—"}
              </p>
            </div>
            <div>
              <p className="text-[11px] text-muted">超额 vs 沪深300</p>
              <p className={["font-num text-[18px]", pnlTone(experiments?.excess_vs_hs300)].join(" ")}>
                {experiments?.excess_vs_hs300 != null ? fmtPct(experiments.excess_vs_hs300) : "—"}
              </p>
            </div>
            <div>
              <p className="text-[11px] text-muted">池外覆盖胜率</p>
              <p className="font-num text-[18px] text-ink">
                {experiments?.pool_override?.win_rate != null
                  ? fmtPct(experiments.pool_override.win_rate)
                  : "—"}
                <span className="ml-1 text-[11px] text-muted">
                  ({experiments?.pool_override?.wins ?? 0}/{experiments?.pool_override?.count ?? 0})
                </span>
              </p>
            </div>
          </div>
          <p className="mt-2 text-[11px] text-muted">
            最差轮次 {experiments?.worst_return != null ? fmtPct(experiments.worst_return) : "—"} ·{" "}
            {experiments?.note || ""}
          </p>
          {(experiments?.pool_override?.items || []).length > 0 ? (
            <div className="mt-3">
              <p className="text-[12px] text-ink">池外决策明细</p>
              <ul className="mt-1 max-h-40 space-y-1 overflow-auto text-[12px] text-muted">
                {(experiments.pool_override.items as any[]).map((it, i) => (
                  <li key={i}>
                    <Badge tone="warn">池外</Badge> {it.trade_date} {it.symbol} @
                    {fmt2(it.price)} → 标价 {fmt2(it.mark_price)}（{fmtPct(it.pnl_pct)}）
                    {it.win ? " 胜" : " 负"}
                    {it.card_id ? (
                      <>
                        {" "}
                        ·{" "}
                        <Link className="text-accent" to={`/memory?card=${it.card_id}`}>
                          卡片
                        </Link>
                      </>
                    ) : null}
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
          <ul className="mt-3 max-h-64 space-y-1 overflow-auto text-[12px] text-muted">
            {(experiments?.rounds || []).map((r: any) => (
              <li key={r.round_id || r.started_at}>
                <span className="font-num text-ink">{formatCnDate(r.started_at)}</span>
                {" → "}
                {r.ended_at ? formatCnDate(r.ended_at) : "进行中"} · 收益{" "}
                {fmtPct(r.realized_return)} · {r.hit_target ? "达标" : "未达标"} · {r.reason}
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      <p className="text-[12px] text-muted">
        初始资金默认 ¥{fmt2(account?.initial_cash ?? 10000)}；T+1：当日买入次日可卖。返回{" "}
        <Link className="text-accent" to="/">
          工作台
        </Link>
        。
      </p>

      {costCorrectionPos ? (
        <PositionCostCorrectionModal
          position={costCorrectionPos}
          accountId={selectedAccountId}
          open
          onClose={() => setCostCorrectionPos(null)}
          onSuccess={() => {
            void refresh().catch((e: Error) => setError(e.message));
          }}
        />
      ) : null}

      {cashCorrectionOpen && account ? (
        <CashCorrectionModal
          accountId={selectedAccountId}
          currentCash={account.cash}
          totalAssets={account.total_assets}
          cumulativePnl={account.cumulative_pnl}
          open
          onClose={() => setCashCorrectionOpen(false)}
          onSuccess={() => {
            void refresh().catch((e: Error) => setError(e.message));
          }}
        />
      ) : null}

      {resetOpen ? (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
          <div className="max-h-[90vh] w-full max-w-lg overflow-y-auto rounded-[8px] border border-line bg-panel p-4 shadow-lg">
            <h2 className="text-[16px] font-semibold text-ink">重新模拟</h2>
            <p className="mt-2 text-[12px] text-down">
              将归档当前全部数据并重新开始（三个账户同时重置）。归档后可于「历史世代」回看，不会静默删除。
            </p>
            <div className="mt-4 space-y-3">
              <label className="block text-[12px] text-muted">
                初始资金（留空则用各账户当前 initial_cash）
                <input
                  type="number"
                  min={1}
                  step={100}
                  className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
                  value={resetInitialCash}
                  onChange={(e) => setResetInitialCash(e.target.value)}
                />
              </label>
              <label className="block text-[12px] text-muted">
                原因（必填）
                <input
                  type="text"
                  className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 text-[13px] text-ink"
                  value={resetReason}
                  onChange={(e) => setResetReason(e.target.value)}
                  placeholder="例如：策略大改，需要同起跑线重跑"
                />
              </label>
              <label className="block text-[12px] text-muted">
                确认（输入 RESET_ALL）
                <input
                  type="text"
                  className="mt-1 w-full rounded-[6px] border border-line bg-elevated px-3 py-2 font-num text-[13px] text-ink"
                  value={resetConfirm}
                  onChange={(e) => setResetConfirm(e.target.value)}
                  placeholder="RESET_ALL"
                />
              </label>
            </div>
            <div className="mt-4 flex flex-wrap gap-2">
              <Button variant="primary" size="sm" disabled={resetBusy} onClick={() => void submitResetAll()}>
                {resetBusy ? "处理中…" : "三账户同时重置"}
              </Button>
              <Button variant="secondary" size="sm" disabled={resetBusy} onClick={() => setResetOpen(false)}>
                取消
              </Button>
            </div>
            <div className="mt-4 border-t border-line pt-3">
              <button
                type="button"
                className="text-[12px] text-accent hover:underline"
                onClick={() => setAdvancedResetOpen((v) => !v)}
              >
                {advancedResetOpen ? "收起高级选项" : "高级：单账户重置"}
              </button>
              {advancedResetOpen ? (
                <div className="mt-3 space-y-2 rounded-[6px] border border-line bg-elevated/30 p-3">
                  <p className="text-[11px] text-down">
                    单独重置会使 Agent vs 机械基准对比失去同代基准；仅在你明确只需重置某一账户时使用。
                  </p>
                  <select
                    className="w-full rounded-[6px] border border-line bg-panel px-2 py-1.5 text-[12px]"
                    value={singleResetAccount}
                    onChange={(e) => setSingleResetAccount(e.target.value as PaperAccountId)}
                  >
                    {ACCOUNT_SWITCHER.map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.label}
                      </option>
                    ))}
                  </select>
                  <input
                    type="text"
                    className="w-full rounded-[6px] border border-line bg-panel px-3 py-2 font-num text-[12px]"
                    value={singleResetConfirm}
                    onChange={(e) => setSingleResetConfirm(e.target.value)}
                    placeholder={`输入 ${singleResetAccount} 确认`}
                  />
                  <Button
                    variant="secondary"
                    size="sm"
                    disabled={resetBusy}
                    onClick={() => void submitSingleReset()}
                  >
                    单账户重置
                  </Button>
                </div>
              ) : null}
            </div>
          </div>
        </div>
      ) : null}
    </div>
  );
}
