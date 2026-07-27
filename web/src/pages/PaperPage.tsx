import { useCallback, useEffect, useMemo, useState, type MouseEvent } from "react";
import { Link, useNavigate } from "react-router-dom";
import {
  Badge,
  Button,
  DataAsOf,
  DemoDataBanner,
  QuoteCell,
  Table,
  TBody,
  TD,
  TH,
  THead,
  TR,
} from "../components/ui";
import { FEE_LABEL_ZH, positionPnlView } from "../lib/tradingFees";

type Position = {
  id: string;
  symbol: string;
  quantity: number;
  cost: number;
  notes?: string | null;
};

type Quote = {
  symbol: string;
  name?: string | null;
  last?: number | null;
  change_pct?: number | null;
  data_asof?: string | null;
  source?: string;
  demo?: boolean;
  ok?: boolean;
};

function fmt2(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(2);
}

function fmt3(n: number | null | undefined): string {
  if (n == null || Number.isNaN(n)) return "—";
  return n.toFixed(3);
}

function pnlTone(n: number | null | undefined): string {
  if (n == null) return "text-muted";
  return n >= 0 ? "text-up" : "text-down";
}

export function PaperPage() {
  const navigate = useNavigate();
  const [positions, setPositions] = useState<Position[]>([]);
  const [quotes, setQuotes] = useState<Record<string, Quote>>({});
  const [anyDemo, setAnyDemo] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const refresh = useCallback(async () => {
    const w = await fetch("/api/memory/working").then((r) => {
      if (!r.ok) throw new Error(r.statusText);
      return r.json();
    });
    const rows = (w.positions || []) as Position[];
    setPositions(rows);
    if (rows.length === 0) {
      setQuotes({});
      setAnyDemo(false);
      return;
    }
    const syms = rows.map((r) => r.symbol).join(",");
    const qres = await fetch(`/api/quotes?symbols=${encodeURIComponent(syms)}`);
    if (!qres.ok) throw new Error(await qres.text());
    const data = await qres.json();
    const map: Record<string, Quote> = {};
    for (const q of data.items || []) {
      map[String(q.symbol)] = q;
      map[String(q.symbol).toUpperCase()] = q;
    }
    for (const r of rows) {
      const hit =
        map[r.symbol] ||
        map[r.symbol.toUpperCase()] ||
        (data.items || []).find(
          (q: Quote) =>
            String(q.symbol).replace(/\D/g, "") === r.symbol.replace(/\D/g, ""),
        );
      if (hit) map[r.symbol] = hit;
    }
    setQuotes(map);
    setAnyDemo(Boolean(data.any_demo));
  }, []);

  useEffect(() => {
    void refresh().catch((e: Error) => setError(e.message));
  }, [refresh]);

  const upsert = async () => {
    const symbol = window.prompt("标的代码");
    if (!symbol?.trim()) return;
    const qty = Number(window.prompt("数量", "100") || "0");
    const cost = Number(window.prompt("买入价（不含佣金）", "0") || "0");
    const res = await fetch("/api/memory/positions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol: symbol.trim(), quantity: qty, cost }),
    });
    if (!res.ok) throw new Error(await res.text());
    await refresh();
  };

  const remove = async (symbol: string, e: MouseEvent) => {
    e.stopPropagation();
    if (!window.confirm(`确认删除模拟持仓 ${symbol}？`)) return;
    const res = await fetch(`/api/memory/positions/${encodeURIComponent(symbol)}`, {
      method: "DELETE",
    });
    if (!res.ok) throw new Error(res.statusText);
    await refresh();
  };

  const rows = useMemo(() => {
    return positions.map((p) => {
      const q = quotes[p.symbol] || quotes[p.symbol.toUpperCase()];
      const last = q?.last != null ? Number(q.last) : null;
      const view = positionPnlView(p.cost, p.quantity, last);
      const mv = last != null ? last * p.quantity : null;
      return { p, q, last, view, mv };
    });
  }, [positions, quotes]);

  const summary = useMemo(() => {
    let net = 0;
    let gross = 0;
    let has = false;
    for (const r of rows) {
      if (r.view.netPnl != null) {
        net += r.view.netPnl;
        has = true;
      }
      if (r.view.grossPnl != null) gross += r.view.grossPnl;
    }
    return { net: has ? net : null, gross: has ? gross : null };
  }, [rows]);

  return (
    <div className="w-full space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">模拟盘持仓</h1>
          <p className="mt-1 text-[13px] text-muted">
            本地工作记忆账本；市值按实时行情估值。费用口径：{FEE_LABEL_ZH}。
          </p>
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" onClick={() => void refresh().catch((e: Error) => setError(e.message))}>
            刷新
          </Button>
          <Button size="sm" onClick={() => void upsert().catch((e: Error) => setError(e.message))}>
            录入持仓
          </Button>
        </div>
      </div>

      {anyDemo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      {positions.length === 0 ? (
        <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
          暂无持仓。点「录入持仓」或从会话工具写入。
        </p>
      ) : (
        <>
          <div className="flex flex-wrap items-baseline gap-x-6 gap-y-2 rounded-[8px] border border-line bg-panel px-4 py-3">
            <div>
              <p className="text-[11px] text-muted">资产 · 累计盈亏（净口径）</p>
              <p className={["mt-0.5 font-num text-[18px] font-semibold", pnlTone(summary.net)].join(" ")}>
                {fmt2(summary.net)}
              </p>
            </div>
            <div>
              <p className="text-[11px] text-muted">毛浮盈合计（参考）</p>
              <p className={["mt-0.5 font-num text-[14px]", pnlTone(summary.gross)].join(" ")}>
                {fmt2(summary.gross)}
              </p>
            </div>
            <p className="text-[11px] text-muted self-end pb-0.5">
              净口径 = 现价相对摊薄成本（已含买入佣金）；卖出费用见各行「卖出预估」
            </p>
          </div>

          <div className="overflow-x-auto rounded-[8px] border border-line bg-panel p-2">
            <Table>
              <THead>
                <TR>
                  <TH>代码</TH>
                  <TH>名称</TH>
                  <TH className="text-right">数量</TH>
                  <TH className="text-right">成本价</TH>
                  <TH className="text-right">现价 / 涨跌</TH>
                  <TH className="text-right">市值</TH>
                  <TH className="text-right">浮盈</TH>
                  <TH className="text-right">卖出预估</TH>
                  <TH className="text-right">操作</TH>
                </TR>
              </THead>
              <TBody>
                {rows.map(({ p, q, view, mv }) => (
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
                          <Badge tone="warn" title="毛浮盈为正但净浮盈为负：涨了但仍未覆盖买入佣金">
                            毛正净负
                          </Badge>
                        ) : null}
                      </div>
                    </TD>
                    <TD>{q?.name || "—"}</TD>
                    <TD className="text-right font-num">{p.quantity}</TD>
                    <TD className="text-right">
                      <p className="font-num text-[12px] text-ink">
                        买入 {fmt2(view.buyPrice)}
                      </p>
                      <p className="font-num text-[11px] text-muted" title={`含买入佣金 ${fmt2(view.buyCommission)}`}>
                        摊薄 {fmt2(view.dilutedCost)}
                      </p>
                    </TD>
                    <TD>
                      <QuoteCell
                        last={q?.last}
                        changePct={q?.change_pct}
                        dataAsOf={q?.data_asof}
                        suffix={q?.demo ? <Badge tone="warn">demo</Badge> : null}
                      />
                    </TD>
                    <TD className="text-right">
                      <p className="font-num">{fmt2(mv)}</p>
                      <DataAsOf value={q?.data_asof} />
                    </TD>
                    <TD className="text-right">
                      <p className={["font-num text-[12px]", pnlTone(view.grossPnl)].join(" ")}>
                        毛 {fmt2(view.grossPnl)}
                      </p>
                      <p className={["font-num text-[12px] font-semibold", pnlTone(view.netPnl)].join(" ")}>
                        净 {fmt2(view.netPnl)}
                      </p>
                      <DataAsOf value={q?.data_asof} />
                    </TD>
                    <TD className="text-right">
                      <p className="font-num text-[12px] text-ink" title="按现价估算的卖出佣金+印花税">
                        费用 {fmt2(view.sellEstimate.total)}
                      </p>
                      <p className="font-num text-[11px] text-muted" title="覆盖双边费用的最低卖价">
                        保本 {fmt3(view.breakEvenSell)}
                      </p>
                    </TD>
                    <TD className="text-right">
                      <Button
                        variant="ghost"
                        size="sm"
                        onClick={(e) => void remove(p.symbol, e).catch((err: Error) => setError(err.message))}
                      >
                        删除
                      </Button>
                    </TD>
                  </TR>
                ))}
              </TBody>
            </Table>
          </div>
        </>
      )}

      <p className="text-[12px] text-muted">
        完整模拟撮合见 paper_trading 插件规划。当前为工作记忆持仓 + 实盘/演示行情估值。返回{" "}
        <Link className="text-accent" to="/">
          工作台
        </Link>
        。
      </p>
    </div>
  );
}
