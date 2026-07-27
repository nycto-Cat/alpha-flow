/**
 * Supply-chain card for stock overview (supplier / customer tabs).
 */
import { useMemo, useState } from "react";
import { Badge, Card, CardHeader } from "../../components/ui";

type Fact = {
  id: string;
  direction: string;
  counterparty: string;
  counterparty_symbol?: string | null;
  relation_type?: string;
  share_of_counterparty?: string | null;
  share_of_revenue?: string | null;
  business_desc?: string | null;
  period?: string | null;
  quality?: string;
  quality_label?: string;
  evidence_text?: string;
  source?: string;
  status?: string;
};

function qualityTone(q?: string): "fresh" | "info" | "warn" | "muted" {
  if (q === "official") return "fresh";
  if (q === "company_qa") return "info";
  if (q === "research_est") return "warn";
  return "muted";
}

export function SupplyChainCard({
  items,
  error,
}: {
  items: Fact[];
  error?: string | null;
}) {
  const [tab, setTab] = useState<"supply" | "consume">("supply");
  const [openId, setOpenId] = useState<string | null>(null);

  const filtered = useMemo(
    () => (items || []).filter((f) => f.direction === tab && f.status !== "rejected"),
    [items, tab],
  );

  return (
    <Card className="hover:border-line">
      <CardHeader
        title="供应链"
        subtitle="法定披露 / 互动易 / 研报估算 · 点击行展开证据"
        action={
          <div className="flex gap-1 rounded border border-line p-0.5">
            {(
              [
                { id: "supply" as const, label: "我为供应商" },
                { id: "consume" as const, label: "我为采购方" },
              ] as const
            ).map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setTab(t.id)}
                className={[
                  "rounded px-2 py-0.5 text-[11px]",
                  tab === t.id ? "bg-elevated text-accent" : "text-muted",
                ].join(" ")}
              >
                {t.label}
              </button>
            ))}
          </div>
        }
      />
      {error ? (
        <p className="px-4 py-3 text-[12px] text-muted">{error}</p>
      ) : filtered.length === 0 ? (
        <p className="px-4 py-6 text-center text-[12px] text-muted">暂无该方向供应链事实</p>
      ) : (
        <div className="overflow-x-auto px-2 pb-3">
          <table className="w-full min-w-[640px] text-left text-[12px]">
            <thead className="text-[11px] text-muted">
              <tr>
                <th className="px-2 py-1.5 font-normal">对方</th>
                <th className="px-2 py-1.5 font-normal">关系</th>
                <th className="px-2 py-1.5 font-normal">占对方份额</th>
                <th className="px-2 py-1.5 font-normal">占自身营收</th>
                <th className="px-2 py-1.5 font-normal">业务</th>
                <th className="px-2 py-1.5 font-normal">质量</th>
                <th className="px-2 py-1.5 font-normal">期间</th>
              </tr>
            </thead>
            <tbody>
              {filtered.map((f) => {
                const open = openId === f.id;
                return (
                  <tr key={f.id} className="border-t border-line/60 align-top">
                    <td colSpan={7} className="px-0 py-0">
                      <button
                        type="button"
                        className="grid w-full grid-cols-7 gap-0 px-2 py-2 text-left hover:bg-elevated/40"
                        onClick={() => setOpenId(open ? null : f.id)}
                      >
                        <span className="text-ink">
                          {f.counterparty}
                          {f.counterparty_symbol ? (
                            <span className="ml-1 font-num text-[10px] text-muted">
                              {f.counterparty_symbol}
                            </span>
                          ) : null}
                        </span>
                        <span className="text-muted">{f.relation_type || "—"}</span>
                        <span className="font-num text-ink">{f.share_of_counterparty || "—"}</span>
                        <span className="font-num text-ink">{f.share_of_revenue || "—"}</span>
                        <span className="truncate text-muted" title={f.business_desc || ""}>
                          {f.business_desc || "—"}
                        </span>
                        <span>
                          <Badge tone={qualityTone(f.quality)}>
                            {f.quality_label || f.quality || "—"}
                          </Badge>
                        </span>
                        <span className="text-muted">{f.period || "—"}</span>
                      </button>
                      {open ? (
                        <div className="mx-2 mb-2 rounded border border-line bg-base px-3 py-2 text-[11px]">
                          <p className="text-muted">证据原文</p>
                          <p className="mt-1 whitespace-pre-wrap text-ink">{f.evidence_text || "—"}</p>
                          {f.source ? (
                            <p className="mt-2 break-all text-muted">
                              来源：
                              {/^https?:\/\//i.test(f.source) ? (
                                <a
                                  className="text-accent"
                                  href={f.source}
                                  target="_blank"
                                  rel="noreferrer"
                                  onClick={(e) => e.stopPropagation()}
                                >
                                  {f.source}
                                </a>
                              ) : (
                                f.source
                              )}
                            </p>
                          ) : null}
                        </div>
                      ) : null}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Card>
  );
}
