import { useCallback, useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import {
  Badge,
  Button,
  Card,
  CardHeader,
  DataAsOf,
  DemoDataBanner,
  QuoteCell,
} from "../components/ui";

type Quote = {
  symbol: string;
  name?: string | null;
  last?: number | null;
  change_pct?: number | null;
  open?: number | null;
  high?: number | null;
  low?: number | null;
  volume?: number | null;
  pe?: number | null;
  pb?: number | null;
  data_asof?: string | null;
  source?: string;
  demo?: boolean;
  ok?: boolean;
  error?: string;
  summary?: string;
};

export function StockPage() {
  const { symbol = "" } = useParams();
  const [quote, setQuote] = useState<Quote | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const load = useCallback(async () => {
    if (!symbol) return;
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/quotes?symbols=${encodeURIComponent(symbol)}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setQuote((data.items || [])[0] || null);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setLoading(false);
    }
  }, [symbol]);

  useEffect(() => {
    void load();
  }, [load]);

  const addWatch = async () => {
    await fetch("/api/memory/watchlist", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ symbol, name: quote?.name || undefined }),
    });
  };

  return (
    <div className="mx-auto max-w-3xl space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <p className="text-[12px] text-muted">
            <Link className="text-accent" to="/">
              工作台
            </Link>{" "}
            / 个股全景
          </p>
          <h1 className="mt-1 font-num text-page font-semibold text-ink">
            {symbol}
            {quote?.name ? (
              <span className="ml-2 text-[16px] font-sans font-normal text-muted">
                {quote.name}
              </span>
            ) : null}
          </h1>
        </div>
        <div className="flex gap-2">
          <Button variant="secondary" size="sm" onClick={() => void load()} disabled={loading}>
            刷新
          </Button>
          <Button variant="secondary" size="sm" onClick={() => void addWatch()}>
            加自选
          </Button>
          <Link to="/chat">
            <Button size="sm">发起分析</Button>
          </Link>
        </div>
      </div>

      {quote?.demo ? <DemoDataBanner /> : null}
      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      <Card className="hover:border-line">
        <CardHeader
          title="行情快照"
          subtitle={quote?.source || "query_quote"}
          action={
            quote?.demo ? <Badge tone="warn">演示</Badge> : <Badge tone="fresh">实盘源</Badge>
          }
        />
        <div className="grid gap-4 px-4 py-4 sm:grid-cols-2">
          <div>
            <p className="text-[11px] text-muted">最新价</p>
            <QuoteCell
              last={quote?.last}
              changePct={quote?.change_pct}
              dataAsOf={quote?.data_asof}
            />
          </div>
          <div className="grid grid-cols-2 gap-3 text-[13px]">
            <Metric label="开盘" value={quote?.open} asof={quote?.data_asof} />
            <Metric label="最高" value={quote?.high} asof={quote?.data_asof} />
            <Metric label="最低" value={quote?.low} asof={quote?.data_asof} />
            <Metric label="成交量" value={quote?.volume} asof={quote?.data_asof} digits={0} />
            <Metric label="PE" value={quote?.pe} asof={quote?.data_asof} />
            <Metric label="PB" value={quote?.pb} asof={quote?.data_asof} />
          </div>
        </div>
        {quote?.summary ? (
          <p className="border-t border-line px-4 py-3 text-[12px] text-muted">{quote.summary}</p>
        ) : null}
      </Card>
    </div>
  );
}

function Metric({
  label,
  value,
  asof,
  digits = 2,
}: {
  label: string;
  value: number | null | undefined;
  asof?: string | null;
  digits?: number;
}) {
  return (
    <div>
      <p className="text-[11px] text-muted">{label}</p>
      <p className="font-num text-ink">
        {value == null || value === ("" as unknown) ? "—" : Number(value).toFixed(digits)}
      </p>
      <DataAsOf value={asof} />
    </div>
  );
}
