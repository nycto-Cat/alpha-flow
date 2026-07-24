/**
 * Factor re-evaluate range picker drawer.
 */
import { useCallback, useEffect, useState } from "react";
import { Button, Drawer } from "../../components/ui";
import {
  PRESET_LABELS,
  fetchDefaultWindow,
  presetRange,
  type DatePresetId,
} from "../../lib/researchWindow";

type Props = {
  open: boolean;
  factorId: string;
  factorName?: string;
  onClose: () => void;
  onError: (e: string | null) => void;
  onDone: (factor: unknown) => void;
};

export function ReEvalDrawer({ open, factorId, factorName, onClose, onError, onDone }: Props) {
  const [preset, setPreset] = useState<DatePresetId>("2y");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [running, setRunning] = useState(false);

  const init = useCallback(async () => {
    const w = await fetchDefaultWindow();
    setStart(w.start);
    setEnd(w.end);
    setPreset("2y");
  }, []);

  useEffect(() => {
    if (open) void init();
  }, [open, init]);

  const applyPreset = (id: DatePresetId) => {
    setPreset(id);
    if (id === "custom") return;
    const r = presetRange(id);
    setStart(r.start);
    setEnd(r.end);
  };

  const submit = async () => {
    onError(null);
    setRunning(true);
    try {
      const res = await fetch(`/api/factors/${factorId}/evaluate`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ start, end, force: true }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      onDone(data.factor);
      onClose();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setRunning(false);
    }
  };

  return (
    <Drawer open={open} title={`重新评估 · ${factorName || factorId}`} onClose={onClose} width={400}>
      <div className="space-y-4 text-[13px]">
        <p className="text-muted">选择评估区间后重跑 IC/ICIR/分层；历史按区间分组，可做多区间对比。</p>
        <div className="flex flex-wrap gap-1">
          {PRESET_LABELS.map((p) => (
            <button
              key={p.id}
              type="button"
              onClick={() => applyPreset(p.id)}
              className={[
                "rounded px-2 py-1 text-[11px] border",
                preset === p.id
                  ? "border-accent bg-elevated text-accent"
                  : "border-line text-muted hover:text-ink",
              ].join(" ")}
            >
              {p.label}
            </button>
          ))}
        </div>
        <div className="grid grid-cols-2 gap-2">
          <label className="space-y-1">
            <span className="text-[11px] text-muted">开始</span>
            <input
              type="date"
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={start}
              onChange={(e) => {
                setStart(e.target.value);
                setPreset("custom");
              }}
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">结束</span>
            <input
              type="date"
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={end}
              onChange={(e) => {
                setEnd(e.target.value);
                setPreset("custom");
              }}
            />
          </label>
        </div>
        <div className="flex justify-end gap-2">
          <Button variant="ghost" size="sm" disabled={running} onClick={onClose}>
            取消
          </Button>
          <Button size="sm" disabled={running || !start || !end} onClick={() => void submit()}>
            {running ? "评估中…" : "开始评估"}
          </Button>
        </div>
      </div>
    </Drawer>
  );
}
