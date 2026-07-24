import { useCallback, useEffect, useState, type MouseEvent } from "react";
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
    const cost = Number(window.prompt("成本价", "0") || "0");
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
    if (!res.ok) throw new Error(await res.text());
    await refresh();
  };

  return (
    <div className="w-full space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">模拟盘持仓</h1>
          <p className="mt-1 text-[13px] text-muted">
            本地工作记忆账本；市值按实时 query_quote 估值，数字旁标注数据截至时间。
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
        <div className="overflow-x-auto rounded-[8px] border border-line bg-panel p-2">
          <Table>
            <THead>
              <TR>
                <TH>代码</TH>
                <TH>名称</TH>
                <TH className="text-right">数量</TH>
                <TH className="text-right">成本</TH>
                <TH className="text-right">现价 / 涨跌</TH>
                <TH className="text-right">市值</TH>
                <TH className="text-right">浮盈</TH>
                <TH className="text-right">操作</TH>
              </TR>
            </THead>
            <TBody>
              {positions.map((p) => {
                const q = quotes[p.symbol] || quotes[p.symbol.toUpperCase()];
                const last = q?.last != null ? Number(q.last) : null;
                const mv = last != null ? last * p.quantity : null;
                const pnl = last != null ? (last - p.cost) * p.quantity : null;
                return (
                  <TR
                    key={p.id}
                    className="cursor-pointer hover:bg-elevated/40"
                    onClick={() => navigate(`/stock/${encodeURIComponent(p.symbol)}`)}
                  >
                    <TD className="font-num text-accent">{p.symbol}</TD>
                    <TD>{q?.name || "—"}</TD>
                    <TD className="text-right font-num">{p.quantity}</TD>
                    <TD className="text-right font-num">{p.cost.toFixed(2)}</TD>
                    <TD>
                      <QuoteCell
                        last={q?.last}
                        changePct={q?.change_pct}
                        dataAsOf={q?.data_asof}
                        suffix={q?.demo ? <Badge tone="warn">demo</Badge> : null}
                      />
                    </TD>
                    <TD className="text-right">
                      <p className="font-num">{mv == null ? "—" : mv.toFixed(2)}</p>
                      <DataAsOf value={q?.data_asof} />
                    </TD>
                    <TD className="text-right">
                      <p
                        className={[
                          "font-num",
                          pnl == null ? "text-muted" : pnl >= 0 ? "text-up" : "text-down",
                        ].join(" ")}
                      >
                        {pnl == null ? "—" : pnl.toFixed(2)}
                      </p>
                      <DataAsOf value={q?.data_asof} />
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
                );
              })}
            </TBody>
          </Table>
        </div>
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
