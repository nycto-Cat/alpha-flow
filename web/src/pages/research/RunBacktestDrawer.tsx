/**
 * Launch backtest drawer: factor picker, date presets, params, compare mode.
 */
import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge, Button, Drawer } from "../../components/ui";
import {
  PRESET_LABELS,
  fetchDefaultWindow,
  loadStoredWindow,
  presetRange,
  saveStoredWindow,
  type DatePresetId,
} from "../../lib/researchWindow";

type FactorOpt = {
  id: string;
  name: string;
  formula?: string | null;
  latest_abs_ic?: number | null;
  latest_ic?: number | null;
  status?: string;
};

type CompareRow = {
  id: string;
  expression: string;
  label: string;
  start: string;
  end: string;
};

type Props = {
  open: boolean;
  onClose: () => void;
  onError: (e: string | null) => void;
  onComplete: (backtestIds: string[]) => void;
  initialExpression?: string;
  initialName?: string;
};

const BENCHMARKS = [
  { id: "sh000300", label: "沪深300" },
  { id: "sh000905", label: "中证500" },
  { id: "sh000852", label: "中证1000" },
];

export function RunBacktestDrawer({
  open,
  onClose,
  onError,
  onComplete,
  initialExpression,
  initialName,
}: Props) {
  const [factors, setFactors] = useState<FactorOpt[]>([]);
  const [factorQuery, setFactorQuery] = useState("");
  const [selectedFactorId, setSelectedFactorId] = useState<string>("");
  const [customExpr, setCustomExpr] = useState(false);
  const [expression, setExpression] = useState(initialExpression || "Ref($close,5)/$close");
  const [name, setName] = useState(initialName || "");
  const [preset, setPreset] = useState<DatePresetId>("2y");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [topk, setTopk] = useState(50);
  const [nDrop, setNDrop] = useState(5);
  const [benchmark, setBenchmark] = useState("sh000300");
  const [running, setRunning] = useState(false);
  const [status, setStatus] = useState<string | null>(null);
  const [compareMode, setCompareMode] = useState(false);
  const [compareRows, setCompareRows] = useState<CompareRow[]>([]);

  const initWindow = useCallback(async () => {
    const stored = loadStoredWindow();
    if (stored) {
      setStart(stored.start);
      setEnd(stored.end);
      setPreset(stored.preset || "custom");
      return;
    }
    const w = await fetchDefaultWindow();
    setStart(w.start);
    setEnd(w.end);
    setPreset("2y");
  }, []);

  useEffect(() => {
    if (!open) return;
    void initWindow();
    void fetch("/api/factors?limit=500&sort=abs_ic")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        const data = await r.json();
        setFactors(data.items || []);
      })
      .catch((e: Error) => onError(e.message));
    if (initialExpression) {
      setExpression(initialExpression);
      setCustomExpr(true);
    }
    if (initialName) setName(initialName);
  }, [open, initWindow, onError, initialExpression, initialName]);

  const filtered = useMemo(() => {
    const q = factorQuery.trim().toLowerCase();
    if (!q) return factors.slice(0, 80);
    return factors
      .filter(
        (f) =>
          f.name.toLowerCase().includes(q) ||
          (f.formula || "").toLowerCase().includes(q) ||
          f.id.toLowerCase().includes(q),
      )
      .slice(0, 80);
  }, [factors, factorQuery]);

  const applyPreset = (id: DatePresetId) => {
    setPreset(id);
    if (id === "custom") return;
    const r = presetRange(id);
    setStart(r.start);
    setEnd(r.end);
  };

  const pickFactor = (f: FactorOpt) => {
    setSelectedFactorId(f.id);
    setCustomExpr(false);
    setExpression(f.formula || "");
    if (!name) setName(f.name);
  };

  const addCompareRow = () => {
    if (!expression.trim() || !start || !end) return;
    setCompareRows((rows) => [
      ...rows,
      {
        id: `${Date.now()}-${rows.length}`,
        expression: expression.trim(),
        label: name || expression.trim().slice(0, 40),
        start,
        end,
      },
    ]);
  };

  const runOne = async (body: Record<string, unknown>) => {
    const res = await fetch("/api/backtests/run", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (!res.ok) throw new Error(await res.text());
    return res.json();
  };

  const submit = async () => {
    onError(null);
    setRunning(true);
    const ids: string[] = [];
    try {
      saveStoredWindow({ start, end, preset });
      if (compareMode && compareRows.length > 0) {
        for (let i = 0; i < compareRows.length; i++) {
          const row = compareRows[i];
          setStatus(`对比运行中 ${i + 1}/${compareRows.length}：${row.label}`);
          const data = await runOne({
            factor_expression: row.expression,
            topk,
            n_drop: nDrop,
            start: row.start,
            end: row.end,
            benchmark,
            universe: "csi300",
            name: `${row.label} · ${row.start}→${row.end}`,
          });
          if (data?.id) ids.push(data.id);
        }
      } else {
        if (!expression.trim()) throw new Error("请选择因子或输入表达式");
        if (!start || !end) throw new Error("请指定时间范围");
        setStatus("回测运行中…");
        const data = await runOne({
          factor_expression: expression.trim(),
          topk,
          n_drop: nDrop,
          start,
          end,
          benchmark,
          universe: "csi300",
          name: name || `${expression.trim().slice(0, 48)} · ${start}→${end}`,
        });
        if (data?.id) ids.push(data.id);
      }
      setStatus(null);
      onComplete(ids);
      onClose();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
      setStatus(null);
    } finally {
      setRunning(false);
    }
  };

  return (
    <Drawer open={open} title="发起回测" onClose={onClose} width={480}>
      <div className="space-y-4 text-[13px]">
        <label className="flex items-center gap-2 text-muted">
          <input
            type="checkbox"
            checked={compareMode}
            onChange={(e) => setCompareMode(e.target.checked)}
          />
          对比模式（勾选多条因子/区间组合批量发起）
        </label>

        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="font-semibold text-ink">因子</span>
            <button
              type="button"
              className="text-[11px] text-accent hover:underline"
              onClick={() => setCustomExpr((v) => !v)}
            >
              {customExpr ? "从库中选择" : "自定义表达式"}
            </button>
          </div>
          {customExpr ? (
            <textarea
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 font-mono text-[12px] text-ink"
              rows={3}
              value={expression}
              onChange={(e) => setExpression(e.target.value)}
              placeholder="qlib 表达式，如 Ref($close,5)/$close"
            />
          ) : (
            <>
              <input
                className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
                placeholder="搜索因子名称 / 表达式"
                value={factorQuery}
                onChange={(e) => setFactorQuery(e.target.value)}
              />
              <div className="max-h-40 space-y-1 overflow-y-auto rounded border border-line p-1">
                {filtered.map((f) => (
                  <button
                    key={f.id}
                    type="button"
                    onClick={() => pickFactor(f)}
                    className={[
                      "flex w-full items-center justify-between gap-2 rounded px-2 py-1.5 text-left",
                      selectedFactorId === f.id ? "bg-elevated text-accent" : "hover:bg-elevated",
                    ].join(" ")}
                  >
                    <span className="truncate text-ink">{f.name}</span>
                    <Badge tone="info">
                      IC {f.latest_abs_ic != null ? Number(f.latest_abs_ic).toFixed(3) : "—"}
                    </Badge>
                  </button>
                ))}
                {filtered.length === 0 ? (
                  <p className="py-4 text-center text-muted">无匹配因子</p>
                ) : null}
              </div>
              {expression ? (
                <p className="font-mono text-[11px] text-muted break-all">{expression}</p>
              ) : null}
            </>
          )}
        </div>

        <div className="space-y-2">
          <span className="font-semibold text-ink">时间范围</span>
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
          <p className="text-[11px] text-muted">默认记住上次区间（本机 localStorage），提交后立即生效无需重启。</p>
        </div>

        <div className="grid grid-cols-3 gap-2">
          <label className="space-y-1">
            <span className="text-[11px] text-muted">topk</span>
            <input
              type="number"
              min={1}
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={topk}
              onChange={(e) => setTopk(Number(e.target.value) || 50)}
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">n_drop</span>
            <input
              type="number"
              min={0}
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={nDrop}
              onChange={(e) => setNDrop(Number(e.target.value) || 0)}
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">基准</span>
            <select
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={benchmark}
              onChange={(e) => setBenchmark(e.target.value)}
            >
              {BENCHMARKS.map((b) => (
                <option key={b.id} value={b.id}>
                  {b.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="block space-y-1">
          <span className="text-[11px] text-muted">名称（可选）</span>
          <input
            className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>

        {compareMode ? (
          <div className="space-y-2 rounded border border-line p-3">
            <div className="flex items-center justify-between">
              <span className="font-semibold text-ink">对比队列</span>
              <Button size="sm" variant="ghost" onClick={addCompareRow}>
                加入当前组合
              </Button>
            </div>
            {compareRows.length === 0 ? (
              <p className="text-[11px] text-muted">选择因子与区间后点「加入」，可添加多条再批量发起。</p>
            ) : (
              <ul className="space-y-1">
                {compareRows.map((r) => (
                  <li
                    key={r.id}
                    className="flex items-center justify-between gap-2 rounded bg-elevated px-2 py-1 text-[11px]"
                  >
                    <span className="truncate text-ink">
                      {r.label} · {r.start}→{r.end}
                    </span>
                    <button
                      type="button"
                      className="text-muted hover:text-up"
                      onClick={() => setCompareRows((rows) => rows.filter((x) => x.id !== r.id))}
                    >
                      移除
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </div>
        ) : null}

        {status ? <p className="text-[12px] text-accent">{status}</p> : null}

        <div className="flex justify-end gap-2 pt-2">
          <Button variant="ghost" size="sm" disabled={running} onClick={onClose}>
            取消
          </Button>
          <Button size="sm" disabled={running} onClick={() => void submit()}>
            {running ? "运行中…" : compareMode ? "批量发起" : "提交回测"}
          </Button>
        </div>
      </div>
    </Drawer>
  );
}
