import { useEffect, useState } from "react";
import { Table, TBody, TD, TH, THead, TR } from "../../components/ui";
import { formatCnDateTime } from "../../lib/dataAsOf";
import type { CorrectionRow } from "./tradeTypes";

function fmt2(n: number) {
  return Number(n).toFixed(2);
}

export function CorrectionsPanel() {
  const [items, setItems] = useState<CorrectionRow[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const res = await fetch("/api/simulation/corrections?limit=200");
        if (!res.ok) throw new Error(await res.text());
        const data = await res.json();
        setItems((data.items || []) as CorrectionRow[]);
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e));
      }
    })();
  }, []);

  if (err) {
    return <p className="text-[13px] text-negative">{err}</p>;
  }
  if (items.length === 0) {
    return (
      <p className="rounded-[8px] border border-line bg-panel py-12 text-center text-[13px] text-muted">
        暂无修正记录。
      </p>
    );
  }

  return (
    <div className="overflow-x-auto rounded-[8px] border border-line bg-panel p-2">
      <Table>
        <THead>
          <TR>
            <TH>时间</TH>
            <TH>代码</TH>
            <TH>方向</TH>
            <TH className="text-right">旧价</TH>
            <TH className="text-right">新价</TH>
            <TH className="text-right">现金变动</TH>
            <TH>理由</TH>
          </TR>
        </THead>
        <TBody>
          {items.map((r) => (
            <TR key={r.id}>
              <TD className="font-num text-[12px] text-muted">{formatCnDateTime(r.created_at)}</TD>
              <TD className="font-num">{r.symbol}</TD>
              <TD>{r.side === "buy" ? "买入" : "卖出"}</TD>
              <TD className="text-right font-num">{fmt2(r.old_price)}</TD>
              <TD className="text-right font-num">{fmt2(r.new_price)}</TD>
              <TD className="text-right font-num">{fmt2(r.cash_diff)}</TD>
              <TD className="max-w-[240px] truncate text-[12px]" title={r.reason}>
                {r.reason}
              </TD>
            </TR>
          ))}
        </TBody>
      </Table>
    </div>
  );
}
