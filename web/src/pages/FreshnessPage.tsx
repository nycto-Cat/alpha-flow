import { useCallback, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { Badge, Banner, Button, Card, CardHeader } from "../components/ui";
import { formatCnDateTime, formatDataAsOf } from "../lib/dataAsOf";

const CATEGORIES: { id: string; label: string }[] = [
  { id: "quote", label: "行情" },
  { id: "news", label: "资讯" },
  { id: "announcement", label: "公告" },
  { id: "fundamental", label: "基本面" },
  { id: "compute", label: "研究数据" },
  { id: "dataset", label: "数据集" },
];

type GapEntry = {
  at?: string;
  expected?: number;
  actual?: number;
  missing_count?: number;
  missing?: string[];
  filled?: number;
  remaining?: number;
  remaining_dates?: string[];
  status?: string;
  summary?: string;
  manual_hint?: string | null;
  start?: string;
  end?: string;
};

type SourceItem = {
  source: string;
  category: string;
  status: string;
  last_success_at: string | null;
  last_data_asof: string | null;
  threshold_min: number;
  age_minutes: number | null;
  minutes_to_threshold: number | null;
  detail: Record<string, unknown>;
  history: Array<{
    at: string;
    status: string;
    last_success_at?: string | null;
    last_data_asof?: string | null;
  }>;
  gap_history?: GapEntry[];
  last_reconcile?: GapEntry | null;
};

type KnowledgeItem = {
  id: string;
  title: string;
  source: string;
  source_type: string;
  data_asof: string | null;
  ingested_at: string | null;
  symbols: string[];
};

type Detail = {
  category: string;
  label: string;
  any_stale: boolean;
  sources: SourceItem[];
  knowledge: KnowledgeItem[];
  tips: string[];
  updated_at: string;
};

function statusTone(s: string): "fresh" | "stale" | "up" | "muted" {
  if (s === "fresh") return "fresh";
  if (s === "stale") return "stale";
  if (s === "down") return "up";
  return "muted";
}

function remainingLabel(mins: number | null | undefined, status: string): string {
  if (mins == null) return "—";
  if (status === "stale" || status === "down" || mins < 0) {
    return `已超阈值 ${Math.abs(Math.round(mins))} 分钟`;
  }
  if (mins < 1) return "即将触及阈值";
  return `剩余 ${Math.round(mins)} 分钟`;
}

function shortDates(dates: string[] | undefined, limit = 10): string {
  if (!dates?.length) return "无";
  const parts = dates.slice(0, limit).map((d) => d.slice(5));
  if (dates.length > limit) parts.push(`…共${dates.length}天`);
  return parts.join("/");
}

export function FreshnessPage() {
  const [params, setParams] = useSearchParams();
  const category = params.get("category") || "quote";
  const [detail, setDetail] = useState<Detail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [reconciling, setReconciling] = useState(false);

  const active = useMemo(
    () => CATEGORIES.find((c) => c.id === category) || CATEGORIES[0],
    [category],
  );
  const isDataset = active.id === "dataset";

  const load = useCallback(async (cat: string) => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/freshness/detail?category=${encodeURIComponent(cat)}`);
      if (!res.ok) throw new Error(await res.text());
      setDetail(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
      setDetail(null);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load(active.id);
  }, [active.id, load]);

  const selectCat = (id: string) => {
    setParams({ category: id });
  };

  const runReconcile = async () => {
    setReconciling(true);
    setError(null);
    try {
      const res = await fetch("/api/freshness/reconcile?fill=true", { method: "POST" });
      if (!res.ok) throw new Error(await res.text());
      await load("dataset");
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setReconciling(false);
    }
  };

  return (
    <div className="w-full space-y-5">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">数据新鲜度</h1>
          <p className="mt-1 text-[13px] text-muted">
            {isDataset
              ? "全区间完整性：交易日历期望日 vs stock_daily / qlib 实有日，含缺口历史。"
              : "按分类查看数据源状态、距阈值剩余、近 24h 历史与知识库入库。"}
          </p>
        </div>
        <div className="flex gap-2">
          <Link to="/plugins" className="text-[12px] text-accent">
            插件配置
          </Link>
          {isDataset ? (
            <Button
              variant="secondary"
              size="sm"
              disabled={reconciling}
              onClick={() => void runReconcile()}
            >
              {reconciling ? "对账中…" : "立即对账"}
            </Button>
          ) : null}
          <Button variant="secondary" size="sm" onClick={() => void load(active.id)}>
            刷新
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap gap-2">
        {CATEGORIES.map((c) => (
          <button
            key={c.id}
            type="button"
            onClick={() => selectCat(c.id)}
            className={[
              "rounded-[8px] border px-3 py-1.5 text-[13px] transition-colors",
              c.id === active.id
                ? "border-accent bg-elevated text-accent"
                : "border-line bg-panel text-muted hover:text-ink",
            ].join(" ")}
          >
            {c.label}
          </button>
        ))}
      </div>

      {error ? <p className="text-[13px] text-up">{error}</p> : null}

      {detail?.any_stale || (detail && detail.sources.length === 0) ? (
        <Banner tone="warn">
          <p className="font-medium">
            {detail.sources.length === 0
              ? `${detail.label} 尚无巡检记录`
              : `${detail.label} 存在过期或不可用数据源`}
          </p>
          <ul className="mt-2 list-disc space-y-1 pl-4 text-[12px]">
            {(detail.tips || []).map((t) => (
              <li key={t}>{t}</li>
            ))}
          </ul>
          <p className="mt-2 text-[12px]">
            排查路径：
            <Link className="mx-1 text-accent" to="/plugins">
              插件页
            </Link>
            ·
            <Link className="mx-1 text-accent" to="/jobs">
              手动执行巡检任务
            </Link>
          </p>
        </Banner>
      ) : null}

      {loading && !detail ? (
        <p className="py-12 text-center text-[13px] text-muted">加载中…</p>
      ) : null}

      {detail ? (
        <>
          <p className="text-[11px] text-muted">
            更新于 {formatCnDateTime(detail.updated_at)} · {detail.sources.length} 个源
          </p>

          <div className="space-y-3">
            {detail.sources.length === 0 ? (
              <Card className="p-6 text-center text-[13px] text-muted hover:border-line">
                {isDataset
                  ? "尚无对账记录。启动 API 后会自动跑全区间核对，或点击「立即对账」。"
                  : "暂无该分类的数据源状态。请在任务页运行「数据新鲜度巡检」。"}
              </Card>
            ) : null}
            {detail.sources.map((s) => (
              <Card key={s.source} className="overflow-hidden hover:border-line">
                <CardHeader
                  title={s.source}
                  subtitle={
                    isDataset
                      ? s.last_reconcile?.summary
                        ? String(s.last_reconcile.summary)
                        : "全区间完整性对账"
                      : `阈值 ${s.threshold_min} 分钟`
                  }
                  action={<Badge tone={statusTone(s.status)}>{s.status}</Badge>}
                />
                {isDataset && s.last_reconcile ? (
                  <div className="grid gap-3 px-4 py-3 sm:grid-cols-2 lg:grid-cols-4">
                    <Meta
                      label="区间"
                      value={`${s.last_reconcile.start || "—"} → ${s.last_reconcile.end || "—"}`}
                    />
                    <Meta
                      label="应有 / 实有"
                      value={`${s.last_reconcile.expected ?? "—"} / ${s.last_reconcile.actual ?? "—"}`}
                    />
                    <Meta
                      label="缺口"
                      value={`${s.last_reconcile.missing_count ?? 0} 天`}
                    />
                    <Meta
                      label="已补 / 仍缺"
                      value={`${s.last_reconcile.filled ?? 0} / ${s.last_reconcile.remaining ?? 0}`}
                    />
                  </div>
                ) : (
                  <div className="grid gap-3 px-4 py-3 sm:grid-cols-2 lg:grid-cols-4">
                    <Meta label="最近成功" value={formatCnDateTime(s.last_success_at)} />
                    <Meta label="数据截至" value={formatDataAsOf(s.last_data_asof)} />
                    <Meta
                      label="数据年龄"
                      value={
                        s.age_minutes == null ? "—" : `${Math.round(s.age_minutes)} 分钟`
                      }
                    />
                    <Meta
                      label="距阈值"
                      value={remainingLabel(s.minutes_to_threshold, s.status)}
                    />
                  </div>
                )}
                {isDataset && s.last_reconcile?.missing?.length ? (
                  <p className="border-t border-line px-4 py-2 text-[12px] text-muted">
                    缺口明细：{shortDates(s.last_reconcile.missing)}
                  </p>
                ) : null}
                {isDataset && s.last_reconcile?.remaining_dates?.length ? (
                  <p className="border-t border-line px-4 py-2 text-[12px] text-up">
                    复核仍缺：{shortDates(s.last_reconcile.remaining_dates)}
                    {s.last_reconcile.manual_hint
                      ? ` · ${s.last_reconcile.manual_hint}`
                      : "（可能为数据源本身缺失）"}
                  </p>
                ) : null}
                {!isDataset && s.detail?.note ? (
                  <p className="border-t border-line px-4 py-2 text-[12px] text-muted">
                    {String(s.detail.note)}
                  </p>
                ) : null}
                <div className="border-t border-line px-4 py-3">
                  <h4 className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted">
                    {isDataset ? "缺口对账历史" : "近 24h 状态时间线"}
                  </h4>
                  {isDataset ? (
                    (s.gap_history || []).length === 0 ? (
                      <p className="mt-2 text-[12px] text-muted">尚无缺口历史。</p>
                    ) : (
                      <ol className="mt-2 max-h-56 space-y-2 overflow-auto">
                        {[...(s.gap_history || [])].reverse().map((h, i) => (
                          <li
                            key={`${h.at}-${i}`}
                            className="rounded-[6px] border border-line bg-elevated/40 px-3 py-2 text-[12px]"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-num text-muted">{formatCnDateTime(h.at)}</span>
                              <Badge tone={statusTone(h.status || "muted")}>
                                {h.status || "—"}
                              </Badge>
                            </div>
                            <p className="mt-1 text-ink">
                              {h.summary ||
                                `应有 ${h.expected ?? "—"}，实有 ${h.actual ?? "—"}，缺 ${h.missing_count ?? 0}`}
                            </p>
                            {h.missing?.length ? (
                              <p className="mt-0.5 text-muted">
                                缺：{shortDates(h.missing)}
                              </p>
                            ) : null}
                          </li>
                        ))}
                      </ol>
                    )
                  ) : (s.history || []).length === 0 ? (
                    <p className="mt-2 text-[12px] text-muted">
                      尚无历史快照（下次巡检后开始累积）。
                    </p>
                  ) : (
                    <ol className="mt-2 max-h-40 space-y-1 overflow-auto">
                      {[...(s.history || [])].reverse().map((h, i) => (
                        <li
                          key={`${h.at}-${i}`}
                          className="flex items-center justify-between gap-2 text-[12px]"
                        >
                          <span className="font-num text-muted">{formatCnDateTime(h.at)}</span>
                          <Badge tone={statusTone(h.status)}>{h.status}</Badge>
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              </Card>
            ))}
          </div>

          {!isDataset ? (
            <Card className="hover:border-line">
              <CardHeader
                title="知识库最近入库"
                subtitle={`${detail.label} 相关条目`}
              />
              <ul className="divide-y divide-line">
                {(detail.knowledge || []).length === 0 ? (
                  <li className="px-4 py-6 text-center text-[13px] text-muted">
                    该分类暂无入库条目
                  </li>
                ) : null}
                {(detail.knowledge || []).map((k) => (
                  <li key={k.id} className="px-4 py-3">
                    <p className="text-[13px] text-ink">{k.title}</p>
                    <p className="mt-1 text-[11px] text-muted">
                      {k.source_type} · {formatDataAsOf(k.data_asof)} · 入库{" "}
                      {formatCnDateTime(k.ingested_at)}
                      {k.symbols?.length ? ` · ${k.symbols.slice(0, 4).join(", ")}` : ""}
                    </p>
                  </li>
                ))}
              </ul>
            </Card>
          ) : null}
        </>
      ) : null}
    </div>
  );
}

function Meta({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-[11px] text-muted">{label}</p>
      <p className="font-num mt-0.5 text-[13px] text-ink">{value}</p>
    </div>
  );
}
