import { useEffect, useState } from "react";
import { Table, TBody, TD, TH, THead, TR } from "../../components/ui";
import { formatCnDateTime } from "../../lib/dataAsOf";
import type { StateCorrectionRow } from "./stateCorrectionTypes";

const TYPE_LABEL: Record<string, string> = {
  position_cost: "持仓成本",
  cash: "现金",
};

function fmt2(n: number) {
  return Number(n).toFixed(2);
}

type Props = {
  accountId: string;
};

export function CorrectionsPanel({ accountId }: Props) {
  const [items, setItems] = useState<StateCorrectionRow[]>([]);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void (async () => {
      try {
        const q = `account_id=${encodeURIComponent(accountId)}&limit=200`;
        const res = await fetch(`/api/simulation/corrections?${q}`);
        if (!res.ok) throw new Error(await res.text());
        const data = await res.json();
        setItems((data.items || []) as StateCorrectionRow[]);
      } catch (e) {
        setErr(e instanceof Error ? e.message : String(e));
      }
    })();
  }, [accountId]);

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
            <TH>类型</TH>
            <TH>标的</TH>
            <TH className="text-right">旧值</TH>
            <TH className="text-right">新值</TH>
            <TH className="text-right">差额</TH>
            <TH>理由</TH>
          </TR>
        </THead>
        <TBody>
          {items.map((r) => (
            <TR key={r.id}>
              <TD className="font-num text-[12px] text-muted">{formatCnDateTime(r.created_at)}</TD>
              <TD>{TYPE_LABEL[r.type] || r.type}</TD>
              <TD className="font-num">{r.symbol || "—"}</TD>
              <TD className="text-right font-num">{fmt2(r.old_value)}</TD>
              <TD className="text-right font-num">{fmt2(r.new_value)}</TD>
              <TD className="text-right font-num">{fmt2(r.diff)}</TD>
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
