import type { ReactNode } from "react";
import { Badge } from "./Badge";
import { Banner } from "./Banner";
import { formatDataAsOf, isDemoSource, parseCitations } from "../../lib/dataAsOf";

/** Inline「截至 MM-DD HH:mm」next to a market number. */
export function DataAsOf({
  value,
  className = "",
}: {
  value: string | Date | null | undefined;
  className?: string;
}) {
  return (
    <span className={`font-num text-[11px] text-muted ${className}`.trim()}>
      {formatDataAsOf(value)}
    </span>
  );
}

/** Unified gray banner for demo / non-live market data. */
export function DemoDataBanner({ className = "" }: { className?: string }) {
  return (
    <div className={className}>
      <Banner tone="muted">演示数据 · 非真实行情</Banner>
    </div>
  );
}

/** Citation chips: source + data_asof (hover shows full source). */
export function CitationBadges({
  citations,
  text,
}: {
  citations?: Array<{ source: string; data_asof?: string | null }>;
  text?: string;
}) {
  const fromText = text ? parseCitations(text) : [];
  const merged = [...(citations || []), ...fromText];
  const seen = new Set<string>();
  const items = merged.filter((c) => {
    const key = `${c.source}|${c.data_asof || ""}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return Boolean(c.source);
  });
  if (items.length === 0) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-1.5">
      {items.map((c) => (
        <Badge
          key={`${c.source}-${c.data_asof}`}
          tone={isDemoSource(c.source) ? "warn" : "muted"}
          title={c.source}
        >
          {shortSource(c.source)} · {formatDataAsOf(c.data_asof)}
        </Badge>
      ))}
    </div>
  );
}

function shortSource(source: string): string {
  const s = source.replace(/^alphaflow\.demo\./, "demo.");
  if (s.length <= 28) return s;
  return `${s.slice(0, 26)}…`;
}

export function QuoteCell({
  last,
  changePct,
  dataAsOf,
  suffix,
}: {
  last: number | string | null | undefined;
  changePct?: number | string | null;
  dataAsOf?: string | null;
  suffix?: ReactNode;
}) {
  const chg = changePct == null || changePct === "" ? null : Number(changePct);
  const tone =
    chg == null || Number.isNaN(chg) ? "text-ink" : chg >= 0 ? "text-up" : "text-down";
  return (
    <div className="text-right">
      <p className={`font-num text-[14px] ${tone}`}>
        {last == null || last === "" ? "—" : Number(last).toFixed(2)}
        {chg != null && !Number.isNaN(chg) ? (
          <span className="ml-2 text-[12px]">
            {chg >= 0 ? "+" : ""}
            {chg.toFixed(2)}%
          </span>
        ) : null}
      </p>
      <div className="mt-0.5 flex items-center justify-end gap-2">
        <DataAsOf value={dataAsOf} />
        {suffix}
      </div>
    </div>
  );
}
