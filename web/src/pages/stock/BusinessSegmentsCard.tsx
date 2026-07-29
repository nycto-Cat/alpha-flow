/**
 * Business segment revenue breakdown (product/industry/region).
 */
import { Card } from "../../components/ui";

type SegmentItem = {
  segment_type?: string;
  segment_name?: string;
  revenue?: number | null;
  revenue_pct?: number | null;
  gross_margin?: number | null;
  source?: string;
};

type Props = {
  payload?: {
    ok?: boolean;
    report_period?: string | null;
    items?: SegmentItem[];
    source?: string | null;
    updated_at?: string | null;
    production_note?: string | null;
    error?: string | null;
  } | null;
};

function fmtPct(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  return `${v.toFixed(2)}%`;
}

function fmtRev(v: number | null | undefined): string {
  if (v == null || Number.isNaN(v)) return "—";
  if (Math.abs(v) >= 1e8) return `${(v / 1e8).toFixed(2)}亿`;
  if (Math.abs(v) >= 1e4) return `${(v / 1e4).toFixed(0)}万`;
  return v.toLocaleString("zh-CN");
}

const TYPE_LABEL: Record<string, string> = {
  product: "产品",
  industry: "行业",
  region: "地区",
};

export function BusinessSegmentsCard({ payload }: Props) {
  const items = payload?.items || [];
  const products = items.filter((i) => i.segment_type === "product");
  const display = (products.length ? products : items).slice(0, 12);
  const maxPct = Math.max(...display.map((i) => i.revenue_pct ?? 0), 1);

  if (!payload?.ok || display.length === 0) {
    return (
      <Card className="p-4">
        <p className="text-[13px] font-medium text-ink">主营构成</p>
        <p className="mt-2 text-[12px] text-muted">
          {payload?.error || "暂无结构化主营构成数据（免费源仅文字介绍或未回填）"}
        </p>
        {payload?.production_note ? (
          <p className="mt-1 text-[11px] text-muted">{payload.production_note}</p>
        ) : null}
      </Card>
    );
  }

  return (
    <Card className="p-4">
      <div className="mb-2 flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-[13px] font-medium text-ink">主营构成</p>
        <p className="text-[11px] text-muted">
          报告期 {payload.report_period} · 来源 {payload.source}
          {payload.updated_at ? ` · 更新 ${payload.updated_at.slice(0, 10)}` : ""}
        </p>
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-[12px]">
          <thead className="text-muted">
            <tr className="border-b border-line">
              <th className="py-1 pr-2 font-normal">类型</th>
              <th className="py-1 pr-2 font-normal">构成</th>
              <th className="py-1 pr-2 font-normal text-right">营收</th>
              <th className="py-1 pr-2 font-normal text-right">占比</th>
              <th className="py-1 font-normal text-right">毛利率</th>
            </tr>
          </thead>
          <tbody>
            {display.map((row, i) => (
              <tr key={`${row.segment_name}-${i}`} className="border-b border-line/50 align-middle">
                <td className="py-1 pr-2 text-muted">
                  {TYPE_LABEL[row.segment_type || ""] || row.segment_type}
                </td>
                <td className="py-1 pr-2">
                  <div className="flex items-center gap-2">
                    <div
                      className="h-2 rounded bg-accent/70"
                      style={{
                        width: `${Math.max(4, ((row.revenue_pct ?? 0) / maxPct) * 80)}px`,
                      }}
                    />
                    <span>{row.segment_name}</span>
                  </div>
                </td>
                <td className="py-1 pr-2 text-right font-num">{fmtRev(row.revenue)}</td>
                <td className="py-1 pr-2 text-right font-num">{fmtPct(row.revenue_pct)}</td>
                <td className="py-1 text-right font-num">
                  {row.gross_margin != null ? fmtPct(row.gross_margin * 100) : "—"}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {payload.production_note ? (
        <p className="mt-2 text-[11px] text-muted">{payload.production_note}</p>
      ) : null}
    </Card>
  );
}
