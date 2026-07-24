import { useCallback, useEffect, useRef, useState } from "react";
import { useNavigate } from "react-router-dom";
import { Badge, Card } from "./ui";
import { formatDataAsOf } from "../lib/dataAsOf";

export type IndexSpotItem = {
  key: string;
  symbol: string;
  code: string;
  market: string;
  name: string;
  last?: number | null;
  change?: number | null;
  change_pct?: number | null;
  amount?: number | null;
  volume?: number | null;
};

type SpotPayload = {
  items: IndexSpotItem[];
  source?: string;
  data_asof?: string | null;
  session_active?: boolean;
  refresh_interval_s?: number;
};

function shortSource(source: string | undefined): string {
  const s = (source || "").toLowerCase();
  if (s.includes("sina")) return "新浪";
  if (s.includes("tencent") || s.includes("gtimg") || s.endsWith(".tx") || s.includes("tencent."))
    return "腾讯";
  if (s.includes("eastmoney") || s.includes("index_spot.em") || s.includes(".em")) return "东财";
  if (!source) return "—";
  return source.length > 12 ? `${source.slice(0, 10)}…` : source;
}

function fmtLast(v: number | null | undefined): string {
  if (v == null || Number.isNaN(Number(v))) return "—";
  const n = Number(v);
  return n >= 1000 ? n.toFixed(2) : n.toFixed(2);
}

function fmtAmount(v: number | null | undefined): string {
  if (v == null || Number.isNaN(Number(v))) return "额 —";
  const n = Number(v);
  if (n >= 1e12) return `额 ${(n / 1e12).toFixed(2)}万亿`;
  if (n >= 1e8) return `额 ${(n / 1e8).toFixed(2)}亿`;
  if (n >= 1e4) return `额 ${(n / 1e4).toFixed(2)}万`;
  return `额 ${n.toFixed(0)}`;
}

function chatPrompt(name: string): string {
  return `分析一下${name}今日走势`;
}

/** Dashboard strip: 6 index cards below the freshness topbar. */
export function IndexTickerBar() {
  const navigate = useNavigate();
  const [data, setData] = useState<SpotPayload | null>(null);
  const [error, setError] = useState<string | null>(null);
  const timerRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    try {
      const res = await fetch("/api/indices/spot");
      if (!res.ok) throw new Error(await res.text());
      const body = (await res.json()) as SpotPayload;
      setData(body);
      setError(null);
      return body;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      return null;
    }
  }, []);

  useEffect(() => {
    let cancelled = false;

    const schedule = (intervalS: number) => {
      if (timerRef.current != null) window.clearTimeout(timerRef.current);
      timerRef.current = window.setTimeout(() => {
        void (async () => {
          if (cancelled) return;
          const body = await load();
          if (cancelled) return;
          const next =
            body?.refresh_interval_s ??
            (body?.session_active ? 60 : body ? 300 : 5);
          schedule(next);
        })();
      }, Math.max(5, intervalS) * 1000);
    };

    void (async () => {
      const body = await load();
      if (cancelled) return;
      schedule(body?.refresh_interval_s ?? (body ? 60 : 5));
    })();

    return () => {
      cancelled = true;
      if (timerRef.current != null) window.clearTimeout(timerRef.current);
    };
  }, [load]);

  const items = data?.items || [];
  const sourceLabel = shortSource(data?.source);
  const asofLabel = formatDataAsOf(data?.data_asof);

  return (
    <section aria-label="大盘指数" className="space-y-2">
      <div className="flex flex-wrap items-center gap-2 text-[12px] text-muted">
        <span className="uppercase tracking-[0.05em]">大盘指数</span>
        <Badge tone={data?.session_active ? "fresh" : "info"} title={data?.source}>
          {sourceLabel}
        </Badge>
        <span className="font-num text-[11px] opacity-80">{asofLabel}</span>
        {error ? <span className="text-up">拉取失败 · {error.slice(0, 80)}</span> : null}
      </div>
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
        {(items.length
          ? items
          : Array.from({ length: 6 }).map((_, i) => ({
              key: `placeholder-${i}`,
              symbol: "",
              code: "",
              market: "",
              name: "—",
              last: null,
              change_pct: null,
              amount: null,
            }))
        ).map((row) => {
          const chg = row.change_pct == null ? null : Number(row.change_pct);
          const up = chg != null && !Number.isNaN(chg) && chg >= 0;
          const down = chg != null && !Number.isNaN(chg) && chg < 0;
          const tone =
            chg == null || Number.isNaN(chg) ? "text-ink" : up ? "text-up" : "text-down";
          const clickable = Boolean(row.name && row.name !== "—");
          return (
            <Card
              key={row.key}
              role={clickable ? "button" : undefined}
              tabIndex={clickable ? 0 : undefined}
              className={[
                "cursor-default px-3 py-2.5",
                clickable ? "cursor-pointer focus-visible:outline focus-visible:outline-1 focus-visible:outline-accent" : "",
              ].join(" ")}
              onClick={() => {
                if (!clickable) return;
                navigate(`/chat?q=${encodeURIComponent(chatPrompt(row.name))}`);
              }}
              onKeyDown={(e) => {
                if (!clickable) return;
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  navigate(`/chat?q=${encodeURIComponent(chatPrompt(row.name))}`);
                }
              }}
            >
              <p className="truncate text-[12px] font-semibold tracking-[0.02em] text-muted">
                {row.name}
              </p>
              <p className={`mt-1 font-num text-[18px] leading-none tabular-nums ${tone}`}>
                {fmtLast(row.last)}
              </p>
              <div className="mt-1.5 flex items-baseline justify-between gap-2">
                <span className={`font-num text-[12px] tabular-nums ${tone}`}>
                  {chg == null || Number.isNaN(chg) ? (
                    "—"
                  ) : (
                    <>
                      <span aria-hidden>{up ? "▲" : down ? "▼" : ""}</span>
                      {up ? "+" : ""}
                      {chg.toFixed(2)}%
                    </>
                  )}
                </span>
                <span className="font-num truncate text-[11px] text-muted tabular-nums">
                  {fmtAmount(row.amount)}
                </span>
              </div>
            </Card>
          );
        })}
      </div>
    </section>
  );
}
