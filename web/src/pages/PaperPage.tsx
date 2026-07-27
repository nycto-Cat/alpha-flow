import { useCallback, useEffect, useMemo, useState, type MouseEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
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

type TabId = "positions" | "trades" | "equity";

function fmt2(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

function fmtPct(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return `${(n * 100).toFixed(2)}%`;
}

function pnlTone(n: number | null | undefined): string {
  if (n == null) return "text-muted";
  return n >= 0 ? "text-up" : "text-down";
}

export function PaperPage() {
  const navigate = useNavigate();
  const [tab, setTab] = useState<TabId>("positions");
  const [account, setAccount] = useState<Account | null>(null);
  const [positions, setPositions] = useState<Position[]>([]);
  const [trades, setTrades] = useState<Trade[]>([]);
  const [equity, setEquity] = useState<EquityPoint[]>([]);
  const [anyDemo, setAnyDemo] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  // order panel
  const [side, setSide] = useState<"buy" | "sell">("buy");
  const [symbol, setSymbol] = useState("");
  const [symName, setSymName] = useState("");
  const [price, setPrice] = useState("");
  const [qty, setQty] = useState(100);
  const [hits, setHits] = useState<SymHit[]>([]);
  const [showHits, setShowHits] = useState(false);

  const refresh = useCallback(async () => {
    const [accRes, posRes, ordRes, eqRes] = await Promise.all([
      fetch("/api/paper/account"),
      fetch("/api/paper/positions"),
      fetch("/api/paper/orders?days=180"),
      fetch("/api/paper/equity?days=180"),
    ]);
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
  }, []);

  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
  }, [refresh]);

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
      };
      const p = Number(price);
      if (p > 0) body.price = p;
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
      await refresh();
      setTab("positions");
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
    const dates = equity.map((e) => e.trade_date);
    return {
      backgroundColor: theme.backgroundColor,
      color: theme.color,
      tooltip: { trigger: "axis", ...theme.tooltip },
      legend: {
        data: ["累计收益", "沪深300"],
        textStyle: theme.legend?.textStyle,
      },
      grid: { left: 48, right: 24, top: 36, bottom: 28 },
      xAxis: {
        type: "category",
        data: dates,
        axisLabel: { color: "#8A8378" },
      },
      yAxis: {
        type: "value",
        axisLabel: {
          color: "#8A8378",
          formatter: (v: number) => `${(v * 100).toFixed(1)}%`,
        },
        splitLine: { lineStyle: { color: "#2E2A23" } },
      },
      series: [
        {
          name: "累计收益",
          type: "line",
          data: equity.map((e) => e.cumulative_return),
          showSymbol: false,
          lineStyle: { width: 2 },
        },
        {
          name: "沪深300",
          type: "line",
          data: equity.map((e) => e.hs300_return ?? null),
          showSymbol: false,
          lineStyle: { width: 1.5, type: "dashed" },
        },
      ],
    };
  }, [equity]);

  return (
    <div className="w-full space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">模拟盘</h1>
          <p className="mt-1 text-[13px] text-muted">
            完整交易闭环：下单 · 资金 · 成交 · 收益曲线。费用口径：{FEE_LABEL_ZH}。
          </p>
        </div>
        <Button
          variant="secondary"
          size="sm"
          onClick={() => void refresh().catch((e: Error) => setError(e.message))}
        >
          刷新
        </Button>
      </div>

      {anyDemo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      {/* 资产卡 */}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {[
          { label: "现金", value: fmt2(account?.cash), tone: "text-ink" },
          { label: "持仓市值", value: fmt2(account?.market_value), tone: "text-ink" },
          { label: "总资产", value: fmt2(account?.total_assets), tone: "text-ink" },
          {
            label: "累计收益（净）",
            value: `${fmt2(account?.cumulative_pnl)}（${fmtPct(account?.cumulative_return)}）`,
            tone: pnlTone(account?.cumulative_pnl),
          },
        ].map((c) => (
          <div key={c.label} className="rounded-[8px] border border-line bg-panel px-4 py-3">
            <p className="text-[11px] text-muted">{c.label}</p>
            <p className={["mt-1 font-num text-[18px] font-semibold", c.tone].join(" ")}>{c.value}</p>
          </div>
        ))}
      </div>

      {/* 下单面板 */}
      <div className="rounded-[8px] border border-line bg-panel px-4 py-4">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="text-[14px] font-medium text-ink">下单</h2>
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
        {side === "buy" && Number(price) > 0 && qty > 0 ? (
          <p className="mt-2 text-[11px] text-muted">
            买入佣金最低 5 元；试算佣金 {fmt2(commissionForNotional(Number(price) * qty))}
          </p>
        ) : null}
      </div>

      {/* tabs */}
      <div className="flex gap-2 border-b border-line pb-2">
        {(
          [
            ["positions", "持仓"],
            ["trades", "成交记录"],
            ["equity", "收益曲线"],
          ] as const
        ).map(([id, label]) => (
          <button
            key={id}
            type="button"
            className={[
              "rounded-[6px] px-3 py-1.5 text-[13px]",
              tab === id ? "bg-accent-dim/40 text-accent" : "text-muted hover:text-ink",
            ].join(" ")}
            onClick={() => setTab(id)}
          >
            {label}
          </button>
        ))}
      </div>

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
                      <Button
                        variant="secondary"
                        size="sm"
                        disabled={sellable <= 0}
                        title={sellable <= 0 ? "T+1，次日可卖" : "卖出"}
                        onClick={(e) => openSell(p, e)}
                      >
                        卖出
                      </Button>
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
                  <TH>关联卡片</TH>
                </TR>
              </THead>
              <TBody>
                {trades.map((t) => (
                  <TR key={t.id}>
                    <TD className="font-num text-[12px] text-muted">
                      {(t.trade_time || t.trade_date || "").replace("T", " ").slice(0, 19)}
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

      <p className="text-[12px] text-muted">
        初始资金默认 ¥{fmt2(account?.initial_cash ?? 10000)}；T+1：当日买入次日可卖。返回{" "}
        <Link className="text-accent" to="/">
          工作台
        </Link>
        。
      </p>
    </div>
  );
}
