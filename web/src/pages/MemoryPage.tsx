import { Fragment, useCallback, useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import ReactECharts from "echarts-for-react";
import { Badge, Banner, Button, Card, CardHeader, Drawer } from "../components/ui";
import { Table, TBody, TD, TH, THead, TR } from "../components/ui/Table";
import { useThemeTokens } from "../styles/tokens";

type TabId = "cards" | "graph" | "knowledge" | "episodic" | "growth";

const TABS: { id: TabId; label: string }[] = [
  { id: "cards", label: "分析卡片" },
  { id: "graph", label: "知识图谱" },
  { id: "knowledge", label: "知识库入库" },
  { id: "episodic", label: "情景记忆" },
  { id: "growth", label: "成长面板" },
];

export function MemoryPage() {
  const [tab, setTab] = useState<TabId>("cards");
  const [error, setError] = useState<string | null>(null);

  return (
    <div className="flex h-full w-full flex-col gap-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">记忆与知识库</h1>
          <p className="mt-1 text-[13px] text-muted">
            工作/情景/卡片入 PostgreSQL+Milvus，图谱入 Neo4j；入库全自动，引用强制带 source 与时间戳。
          </p>
        </div>
        <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1">
          {TABS.map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTab(t.id)}
              className={[
                "rounded-[6px] px-3 py-1.5 text-[12px] transition-colors duration-150",
                tab === t.id
                  ? "bg-elevated text-accent"
                  : "text-muted hover:text-ink",
              ].join(" ")}
            >
              {t.label}
            </button>
          ))}
        </div>
      </header>

      {error ? (
        <Banner tone="up">
          <span>{error}</span>
        </Banner>
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto">
        {tab === "cards" ? <CardsTab onError={setError} /> : null}
        {tab === "graph" ? <GraphTab onError={setError} /> : null}
        {tab === "knowledge" ? <KnowledgeTab onError={setError} /> : null}
        {tab === "episodic" ? <EpisodicTab onError={setError} /> : null}
        {tab === "growth" ? <GrowthTab onError={setError} /> : null}
      </div>
    </div>
  );
}

function CardsTab({ onError }: { onError: (e: string | null) => void }) {
  const [items, setItems] = useState<any[]>([]);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    const res = await fetch("/api/memory/cards?limit=200");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);
  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const scanDemo = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/memory/cards/scan-demo", { method: "POST" });
      if (!res.ok) throw new Error(await res.text());
      await load();
    } finally {
      setBusy(false);
    }
  };

  const clearDemo = async () => {
    if (!window.confirm("确认删除全部演示期污染卡片（含回检结果）？")) return;
    setBusy(true);
    try {
      const res = await fetch("/api/memory/cards/demo-polluted", { method: "DELETE" });
      if (!res.ok) throw new Error(await res.text());
      await load();
    } finally {
      setBusy(false);
    }
  };

  const reviewAgain = async () => {
    setBusy(true);
    try {
      const res = await fetch("/api/memory/cards/review?review_again=true", { method: "POST" });
      if (!res.ok) throw new Error(await res.text());
      await load();
    } finally {
      setBusy(false);
    }
  };

  const hitBadge = (c: any) => {
    if (c.demo_polluted) return <Badge tone="muted">演示隔离</Badge>;
    if (c.verdict === "no_price") return <Badge tone="warn">缺价</Badge>;
    if (c.verdict === "neutral_unverified") return <Badge tone="info">中性未验证</Badge>;
    if (c.hit === true) return <Badge tone="fresh">命中</Badge>;
    if (c.hit === false) return <Badge tone="stale">未命中</Badge>;
    return <span className="text-muted">待回检</span>;
  };

  return (
    <Card>
      <CardHeader
        title="分析卡片"
        subtitle="证据行强制含 [来源, 截至时间]；点击行展开回检详情"
        action={
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void scanDemo().catch((e: Error) => onError(e.message))}>
              扫描演示污染
            </Button>
            <Button size="sm" variant="secondary" disabled={busy} onClick={() => void clearDemo().catch((e: Error) => onError(e.message))}>
              清除演示卡
            </Button>
            <Button size="sm" disabled={busy} onClick={() => void reviewAgain().catch((e: Error) => onError(e.message))}>
              {busy ? "处理中…" : "重跑回检"}
            </Button>
          </div>
        }
      />
      <Table>
        <THead>
          <TR>
            <TH>标的</TH>
            <TH>观点</TH>
            <TH>置信度</TH>
            <TH>产出角色</TH>
            <TH>时效</TH>
            <TH>回检</TH>
            <TH>证据摘录</TH>
          </TR>
        </THead>
        <TBody>
          {items.length === 0 ? (
            <TR>
              <TD className="text-muted" colSpan={7}>
                尚无卡片。完成一轮对话后将自动入库。
              </TD>
            </TR>
          ) : null}
          {items.map((c) => {
            const open = expanded === c.id;
            const rr = c.review_result || {};
            return (
              <Fragment key={c.id}>
                <TR
                  className={c.demo_polluted ? "opacity-60" : undefined}
                  onClick={() => setExpanded(open ? null : c.id)}
                >
                  <TD mono>
                    {c.symbol ? (
                      <Link className="text-accent hover:underline" to={`/stock/${encodeURIComponent(c.symbol)}`}>
                        {c.symbol}
                      </Link>
                    ) : (
                      "—"
                    )}
                  </TD>
                  <TD>{c.view}</TD>
                  <TD mono>{Number(c.confidence || 0).toFixed(2)}</TD>
                  <TD>{c.created_by}</TD>
                  <TD className="text-muted text-[12px]">
                    {c.expires_at ? String(c.expires_at).slice(0, 16) : "—"}
                  </TD>
                  <TD>{hitBadge(c)}</TD>
                  <TD className="max-w-[320px] truncate text-[12px] text-muted">
                    {(c.evidence || [])[0] || "—"}
                  </TD>
                </TR>
                {open ? (
                  <TR>
                    <TD colSpan={7} className="bg-elevated/40">
                      <div className="space-y-2 px-1 py-2 text-[12px]">
                        <p className="font-medium text-ink">{c.title}</p>
                        {c.demo_polluted ? (
                          <p className="text-warn">演示期卡片（已隔离），不计入命中率。</p>
                        ) : null}
                        {rr && (rr.baseline_price != null || rr.reason) ? (
                          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                            <ReviewMeta
                              label="基准价 / 日期"
                              value={`${rr.baseline_price ?? "—"} @ ${rr.baseline_date ?? "—"}`}
                            />
                            <ReviewMeta
                              label="回检价 / 日期"
                              value={`${rr.review_price ?? "—"} @ ${rr.review_date ?? "—"}`}
                            />
                            <ReviewMeta
                              label="区间涨跌幅"
                              value={
                                rr.pct_change_pct != null
                                  ? `${Number(rr.pct_change_pct).toFixed(2)}%`
                                  : "—"
                              }
                            />
                            <ReviewMeta
                              label="判定"
                              value={rr.verdict || (c.hit == null ? "—" : c.hit ? "hit" : "miss")}
                            />
                          </div>
                        ) : (
                          <p className="text-muted">尚无回检结果。到期后自动回检，或点击「重跑回检」。</p>
                        )}
                        {rr.reason || rr.note ? (
                          <p className="text-ink">理由：{rr.reason || rr.note}</p>
                        ) : null}
                        {rr.baseline_source ? (
                          <p className="text-muted">
                            基准来源 {rr.baseline_source} · 回检来源 {rr.review_source || "stock_daily.close"}
                            （禁止盘中实时价）
                          </p>
                        ) : null}
                      </div>
                    </TD>
                  </TR>
                ) : null}
              </Fragment>
            );
          })}
        </TBody>
      </Table>
    </Card>
  );
}

function ReviewMeta({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[6px] border border-line bg-panel px-2 py-1.5">
      <div className="text-[11px] text-muted">{label}</div>
      <div className="font-mono text-ink">{value}</div>
    </div>
  );
}

function GraphTab({ onError }: { onError: (e: string | null) => void }) {
  const { tokens, themeId } = useThemeTokens();
  const [q, setQ] = useState("");
  const [rel, setRel] = useState("");
  const [pathA, setPathA] = useState("");
  const [pathB, setPathB] = useState("");
  const [graph, setGraph] = useState<{
    nodes: any[];
    edges: any[];
    stats?: any;
    sampled?: boolean;
    sample_note?: string;
  }>({
    nodes: [],
    edges: [],
  });
  const [highlight, setHighlight] = useState<Set<string>>(new Set());

  const load = useCallback(async () => {
    const params = new URLSearchParams();
    if (q.trim()) params.set("q", q.trim());
    if (rel.trim()) params.set("rel", rel.trim());
    const res = await fetch(`/api/memory/graph?${params}`);
    if (!res.ok) throw new Error(await res.text());
    setGraph(await res.json());
    setHighlight(new Set());
  }, [q, rel]);

  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const option = useMemo(() => {
    const cats = ["Company", "Industry", "Person", "Event", "Concept"];
    const labelColor: Record<string, string> = {
      Company: tokens.accent,
      Industry: tokens.down,
      Person: tokens.info,
      Event: tokens.warn,
      Concept: tokens.text.muted,
    };
    return {
      backgroundColor: "transparent",
      tooltip: {
        backgroundColor: tokens.bg.elevated,
        borderColor: tokens.border.line,
        textStyle: { color: tokens.text.primary },
        formatter: (p: any) => {
          if (p?.dataType === "edge") {
            return p.data?.relType || p.data?.name || "";
          }
          const d = p?.data || {};
          const title = d.name || "";
          // stockCode: API `symbol` remapped — echarts reserves `symbol` for marker shape
          if (d.stockCode) return `${title}<br/>代码 ${d.stockCode}`;
          return title;
        },
      },
      legend: {
        data: cats,
        textStyle: { color: tokens.text.muted },
        bottom: 0,
      },
      series: [
        {
          type: "graph",
          layout: "force",
          roam: true,
          draggable: true,
          categories: cats.map((c) => ({ name: c, itemStyle: { color: labelColor[c] } })),
          force: { repulsion: 180, edgeLength: [60, 140] },
          label: { show: true, color: tokens.text.primary, fontSize: 11 },
          edgeLabel: {
            show: true,
            formatter: (p: any) => p.data.relType || p.data.name || "",
            color: tokens.text.muted,
            fontSize: 10,
          },
          lineStyle: { color: tokens.border.line, curveness: 0.12 },
          data: (graph.nodes || []).map((n) => ({
            id: n.id,
            name: n.name,
            stockCode: n.symbol || undefined,
            category: Math.max(0, cats.indexOf(n.label)),
            symbolSize: highlight.has(n.id) ? 28 : 18,
            itemStyle: highlight.has(n.id)
              ? { borderColor: tokens.accent, borderWidth: 2 }
              : undefined,
          })),
          links: (graph.edges || []).map((e) => ({
            source: e.source,
            target: e.target,
            relType: e.type,
            name: e.type,
            lineStyle: highlight.has(e.id)
              ? { color: tokens.accent, width: 2 }
              : { width: 1 },
          })),
        },
      ],
    };
  }, [graph, highlight, tokens, themeId]);

  const onChartClick = async (params: any) => {
    if (params.dataType !== "node" || !params.data?.id) return;
    const res = await fetch(`/api/memory/graph/expand/${encodeURIComponent(params.data.id)}`);
    if (!res.ok) return;
    const extra = await res.json();
    setGraph((prev) => {
      const nmap = new Map(prev.nodes.map((n) => [n.id, n]));
      for (const n of extra.nodes || []) nmap.set(n.id, n);
      const emap = new Map(prev.edges.map((e) => [e.id, e]));
      for (const e of extra.edges || []) emap.set(e.id, e);
      return { ...prev, nodes: [...nmap.values()], edges: [...emap.values()] };
    });
  };

  const runPath = async () => {
    if (!pathA || !pathB) return;
    const res = await fetch(
      `/api/memory/graph/path?a=${encodeURIComponent(pathA)}&b=${encodeURIComponent(pathB)}`,
    );
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setGraph((prev) => ({
      ...prev,
      nodes: mergeUnique(prev.nodes, data.nodes || []),
      edges: mergeUnique(prev.edges, data.edges || []),
    }));
    setHighlight(new Set([...(data.nodes || []).map((n: any) => n.id), ...(data.edges || []).map((e: any) => e.id)]));
  };

  return (
    <div className="grid gap-4 lg:grid-cols-[260px_1fr]">
      <aside className="space-y-3 rounded-[8px] border border-line bg-panel p-3">
        <label className="block text-[12px] text-muted">
          搜索实体
          <input
            className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink"
            value={q}
            onChange={(e) => setQ(e.target.value)}
            placeholder="平安银行 / 000001"
          />
        </label>
        <label className="block text-[12px] text-muted">
          关系过滤（逗号分隔）
          <input
            className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink"
            value={rel}
            onChange={(e) => setRel(e.target.value)}
            placeholder="BELONGS_TO,MENTIONED_IN"
          />
        </label>
        <Button onClick={() => void load().catch((e: Error) => onError(e.message))}>刷新图谱</Button>
        <div className="border-t border-line pt-3">
          <p className="text-[12px] text-muted">两实体路径高亮</p>
          <input
            className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink"
            value={pathA}
            onChange={(e) => setPathA(e.target.value)}
            placeholder="实体 A"
          />
          <input
            className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink"
            value={pathB}
            onChange={(e) => setPathB(e.target.value)}
            placeholder="实体 B"
          />
          <Button
            className="mt-2"
            variant="secondary"
            onClick={() => void runPath().catch((e: Error) => onError(e.message))}
          >
            高亮路径
          </Button>
        </div>
        <p className="text-[12px] text-muted">
          节点 {(graph.stats || {}).nodes ?? graph.nodes.length} · 关系{" "}
          {(graph.stats || {}).relationships ?? graph.edges.length}
          {graph.sampled && graph.sample_note ? (
            <>
              <br />
              <span className="text-muted">{graph.sample_note}</span>
            </>
          ) : null}
        </p>
        <p className="text-[11px] text-muted">点击节点展开 1 度关系；边上文字为关系类型。</p>
      </aside>
      <div className="min-h-[520px] rounded-[8px] border border-line bg-panel">
        <ReactECharts
          option={option}
          style={{ height: 520, width: "100%" }}
          onEvents={{ click: onChartClick }}
        />
      </div>
    </div>
  );
}

function mergeUnique(a: any[], b: any[]) {
  const m = new Map(a.map((x) => [x.id, x]));
  for (const x of b) m.set(x.id, x);
  return [...m.values()];
}

function KnowledgeTab({ onError }: { onError: (e: string | null) => void }) {
  type SourceFilter = "" | "rss" | "announcement" | "report" | "session" | "card";
  const FILTERS: { id: SourceFilter; label: string }[] = [
    { id: "", label: "全部" },
    { id: "rss", label: "新闻(rss)" },
    { id: "announcement", label: "公告" },
    { id: "report", label: "研报" },
    { id: "session", label: "会话总结" },
    { id: "card", label: "分析卡片" },
  ];

  const [stats, setStats] = useState<any>(null);
  const [items, setItems] = useState<any[]>([]);
  const [filter, setFilter] = useState<SourceFilter>("");
  const [dragOver, setDragOver] = useState(false);
  const [selected, setSelected] = useState<any | null>(null);
  const [clearing, setClearing] = useState(false);

  const refresh = useCallback(async () => {
    const qs = new URLSearchParams();
    qs.set("limit", "80");
    if (filter) qs.set("source_type", filter);
    const [s, k] = await Promise.all([
      fetch("/api/memory/knowledge/stats").then((r) => r.json()),
      fetch(`/api/memory/knowledge?${qs.toString()}`).then((r) => r.json()),
    ]);
    setStats(s);
    setItems(k.items || []);
  }, [filter]);

  useEffect(() => {
    void refresh().catch((e: Error) => onError(e.message));
  }, [refresh, onError]);

  const upload = async (file: File) => {
    const fd = new FormData();
    fd.append("file", file);
    fd.append("symbols", "600519");
    const res = await fetch("/api/memory/knowledge/upload", { method: "POST", body: fd });
    if (!res.ok) throw new Error(await res.text());
    await refresh();
  };

  const clearDemo = async () => {
    if (!window.confirm("确认清空所有 rss:demo:* 演示知识条目？（含向量与图谱关系）")) return;
    setClearing(true);
    try {
      const res = await fetch("/api/memory/knowledge/demo", { method: "DELETE" });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      onError(null);
      window.alert(`已清空演示条目 ${data.deleted ?? 0} 条`);
      setSelected(null);
      await refresh();
    } catch (e) {
      onError(e instanceof Error ? e.message : String(e));
    } finally {
      setClearing(false);
    }
  };

  const demoCount = Number(stats?.demo_rss_count ?? stats?.demo_rss?.count ?? 0);

  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {(stats?.by_source || []).map((s: any) => (
          <div key={s.source_type} className="rounded-[8px] border border-line bg-panel px-3 py-3">
            <p className="text-[11px] uppercase tracking-wide text-muted">{s.source_type}</p>
            <p className="mt-1 font-num text-[22px] text-ink">{s.count}</p>
            <p className="text-[11px] text-muted">
              最近 {s.last_ingested_at ? String(s.last_ingested_at).slice(0, 19) : "—"}
            </p>
          </div>
        ))}
        <div className="rounded-[8px] border border-line bg-panel px-3 py-3">
          <p className="text-[11px] uppercase tracking-wide text-muted">演示 RSS</p>
          <p className="mt-1 font-num text-[22px] text-muted">{demoCount}</p>
          <p className="text-[11px] text-muted">不计入 rss 真实量</p>
        </div>
        <div className="rounded-[8px] border border-line bg-panel px-3 py-3">
          <p className="text-[11px] uppercase tracking-wide text-muted">失败 / 待重试</p>
          <p className="mt-1 font-num text-[22px] text-up">{stats?.failed_jobs ?? 0}</p>
          <p className="text-[11px] text-muted">pending {stats?.pending_jobs ?? 0}</p>
        </div>
      </div>

      <div
        className={[
          "rounded-[8px] border border-dashed px-4 py-8 text-center transition-colors duration-150",
          dragOver ? "border-accent bg-elevated" : "border-line bg-panel",
        ].join(" ")}
        onDragOver={(e) => {
          e.preventDefault();
          setDragOver(true);
        }}
        onDragLeave={() => setDragOver(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragOver(false);
          const f = e.dataTransfer.files?.[0];
          if (f) void upload(f).catch((err: Error) => onError(err.message));
        }}
      >
        <p className="text-ink">拖拽研报（pdf / md / txt）到此处自动入库</p>
        <label className="mt-3 inline-block cursor-pointer text-[13px] text-accent">
          或选择文件
          <input
            type="file"
            className="hidden"
            accept=".pdf,.md,.txt,.csv"
            onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void upload(f).catch((err: Error) => onError(err.message));
            }}
          />
        </label>
        <div className="mt-3 flex flex-wrap justify-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            onClick={() =>
              void fetch("/api/memory/knowledge/rss", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ url: "https://www.cls.cn/node/api/rss", limit: 5 }),
              })
                .then(async (r) => {
                  const data = await r.json().catch(() => ({}));
                  if (!r.ok) throw new Error(JSON.stringify(data));
                  const failed = (data.items || []).filter((x: any) => x?.ok === false || x?.error);
                  if (failed.length && !(data.items || []).some((x: any) => x?.id || x?.deduped != null)) {
                    onError(`RSS 抓取失败：${failed[0]?.error || "unknown"}（演示工具关闭时不写 demo）`);
                  }
                  await refresh();
                })
                .catch((e: Error) => onError(e.message))
            }
          >
            抓取 RSS 新闻
          </Button>
          <Button
            variant="secondary"
            size="sm"
            onClick={() =>
              void fetch("/api/memory/knowledge/retry", { method: "POST" })
                .then(() => refresh())
                .catch((e: Error) => onError(e.message))
            }
          >
            重试失败队列
          </Button>
          <Button
            variant="secondary"
            size="sm"
            disabled={clearing || demoCount === 0}
            onClick={() => void clearDemo()}
          >
            {clearing ? "清空中…" : `清空演示条目 (${demoCount})`}
          </Button>
        </div>
      </div>

      <div className="flex flex-wrap gap-1 rounded-[8px] border border-line bg-panel p-1">
        {FILTERS.map((f) => (
          <button
            key={f.id || "all"}
            type="button"
            onClick={() => setFilter(f.id)}
            className={[
              "rounded-[6px] px-3 py-1.5 text-[12px] transition-colors duration-150",
              filter === f.id ? "bg-elevated text-accent" : "text-muted hover:text-ink",
            ].join(" ")}
          >
            {f.label}
          </button>
        ))}
      </div>

      <Card>
        <CardHeader title="最近入库" subtitle="点击行查看全文与来源链接" />
        <Table>
          <THead>
            <TR>
              <TH>标题</TH>
              <TH>来源类型</TH>
              <TH>source</TH>
              <TH>data_asof</TH>
              <TH>标的</TH>
            </TR>
          </THead>
          <TBody>
            {items.length === 0 ? (
              <TR>
                <TD colSpan={5}>
                  <p className="py-8 text-center text-[13px] text-muted">暂无条目</p>
                </TD>
              </TR>
            ) : null}
            {items.map((it) => (
              <TR
                key={it.id}
                className="cursor-pointer hover:bg-elevated/60"
                onClick={() => setSelected(it)}
              >
                <TD>
                  <span className="inline-flex flex-wrap items-center gap-1.5">
                    <span>{it.title}</span>
                    {it.is_demo ? <Badge tone="muted">演示</Badge> : null}
                  </span>
                </TD>
                <TD>
                  <Badge>{it.source_type}</Badge>
                </TD>
                <TD className="max-w-[220px] truncate text-[12px] text-muted" title={it.source}>
                  {it.source}
                </TD>
                <TD mono className="text-[12px]">
                  {String(it.data_asof || "").slice(0, 19)}
                </TD>
                <TD mono>{(it.symbols || []).join(",") || "—"}</TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </Card>

      {(stats?.dead_letters || []).length ? (
        <Card>
          <CardHeader title="失败 / 死信" subtitle="指数退避重试后仍失败的任务" />
          <ul className="space-y-2 px-3 pb-3 text-[12px] text-muted">
            {stats.dead_letters.map((j: any) => (
              <li key={j.id}>
                [{j.status}] {j.source_type} · attempts={j.attempts} · {j.last_error}
              </li>
            ))}
          </ul>
        </Card>
      ) : null}

      <Drawer
        open={Boolean(selected)}
        title={selected?.is_demo ? "知识详情（演示）" : "知识详情"}
        onClose={() => setSelected(null)}
        width={480}
      >
        {selected ? (
          <div className="space-y-4 text-[13px]">
            <div>
              <p className="text-[11px] uppercase tracking-wide text-muted">标题</p>
              <h3 className="mt-1 text-[16px] font-semibold text-ink">{selected.title}</h3>
              {selected.is_demo ? (
                <div className="mt-2">
                  <Badge tone="muted">演示</Badge>
                </div>
              ) : null}
            </div>
            <div>
              <p className="text-[11px] uppercase tracking-wide text-muted">摘要正文</p>
              <pre className="mt-1 whitespace-pre-wrap rounded-[8px] border border-line bg-elevated p-3 font-sans text-[13px] leading-relaxed text-ink">
                {selected.body || selected.excerpt || "—"}
              </pre>
            </div>
            <div className="grid gap-3 sm:grid-cols-2">
              <div>
                <p className="text-[11px] uppercase tracking-wide text-muted">来源类型</p>
                <p className="mt-1 text-ink">{selected.source_type}</p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-wide text-muted">关联标的</p>
                <p className="mt-1 font-num text-ink">
                  {(selected.symbols || []).join(", ") || "—"}
                </p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-wide text-muted">data_asof</p>
                <p className="mt-1 font-num text-ink">{String(selected.data_asof || "—")}</p>
              </div>
              <div>
                <p className="text-[11px] uppercase tracking-wide text-muted">入库时间</p>
                <p className="mt-1 font-num text-ink">{String(selected.ingested_at || "—")}</p>
              </div>
            </div>
            <div>
              <p className="text-[11px] uppercase tracking-wide text-muted">source</p>
              <p className="mt-1 break-all font-num text-[12px] text-muted">{selected.source}</p>
              {selected.source_url ? (
                <a
                  href={selected.source_url}
                  target="_blank"
                  rel="noreferrer"
                  className="mt-2 inline-flex text-[13px] text-accent hover:underline"
                >
                  打开原始链接 ↗
                </a>
              ) : (
                <p className="mt-2 text-[12px] text-muted">无可用原始链接</p>
              )}
            </div>
            <div>
              <p className="text-[11px] uppercase tracking-wide text-muted">内容 hash</p>
              <p className="mt-1 break-all font-num text-[11px] text-muted">
                {selected.content_hash || "—"}
              </p>
            </div>
          </div>
        ) : null}
      </Drawer>
    </div>
  );
}

function EpisodicTab({ onError }: { onError: (e: string | null) => void }) {
  const [items, setItems] = useState<any[]>([]);
  const load = useCallback(async () => {
    const res = await fetch("/api/memory/episodic");
    if (!res.ok) throw new Error(await res.text());
    setItems((await res.json()).items || []);
  }, []);
  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  return (
    <div className="space-y-3">
      {items.length === 0 ? (
        <p className="py-12 text-center text-[13px] text-muted">尚无情景记忆。会话结束后自动总结入库。</p>
      ) : null}
      {items.map((e) => (
        <article key={e.id} className="rounded-[8px] border border-line bg-panel px-4 py-3">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h3 className="text-[14px] text-ink">{e.title}</h3>
              <p className="mt-1 text-[12px] text-muted">{String(e.created_at || "").slice(0, 19)}</p>
            </div>
            <Button
              variant="ghost"
              size="sm"
              onClick={() =>
                void fetch(`/api/memory/episodic/${e.id}`, { method: "DELETE" })
                  .then(load)
                  .catch((err: Error) => onError(err.message))
              }
            >
              删除
            </Button>
          </div>
          <p className="mt-2 whitespace-pre-wrap text-[13px] text-ink">{e.summary}</p>
          <p className="mt-2 text-[12px] text-muted">
            标的 {(e.symbols || []).join(", ") || "—"}
          </p>
        </article>
      ))}
    </div>
  );
}

function GrowthTab({ onError }: { onError: (e: string | null) => void }) {
  const [items, setItems] = useState<any[]>([]);
  const load = useCallback(() => {
    return fetch("/api/memory/growth")
      .then((r) => r.json())
      .then((d) => setItems(d.items || []));
  }, []);
  useEffect(() => {
    void load().catch((e: Error) => onError(e.message));
  }, [load, onError]);

  const real = items.filter((g) => g.group === "real" || (!g.group && g.dimension !== "prediction"));
  const pred = items.find((g) => g.group === "prediction" || g.dimension === "prediction");
  const demo = items.find((g) => g.group === "demo_isolated");

  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-2">
        {real.length === 0 ? (
          <p className="col-span-full py-12 text-center text-[13px] text-muted">
            暂无成长数据。产出分析卡片后按角色累计命中率（演示卡已隔离）。
          </p>
        ) : null}
        {real.map((g) => (
          <article key={g.role_id} className="rounded-[8px] border border-line bg-panel px-4 py-4">
            <h3 className="text-[14px] text-accent">{g.role_id}</h3>
            <p className="mt-2 font-num text-[28px] text-ink">{(g.hit_rate * 100).toFixed(0)}%</p>
            <p className="text-[12px] text-muted">
              真实卡片 {g.cards_total} · 可判定回检 {g.cards_reviewed ?? "—"} · 命中 {g.cards_hit}
              {g.cards_neutral_unverified ? ` · 中性未验证 ${g.cards_neutral_unverified}` : ""}
            </p>
            <p className="mt-3 text-[13px] text-ink">{g.report}</p>
          </article>
        ))}
      </div>

      {pred ? (
        <article className="rounded-[8px] border border-accent-dim/40 bg-panel px-4 py-4">
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-[14px] text-accent">量化研究员 · 预测维度</h3>
            <Badge tone="info">T+1</Badge>
          </div>
          <p className="mt-2 font-num text-[28px] text-ink">
            {((pred.hit_rate || 0) * 100).toFixed(0)}%
          </p>
          <p className="text-[12px] text-muted">
            近30日可判定 {pred.cards_reviewed ?? pred.cards_total ?? "—"} · 命中 {pred.cards_hit}
            {pred.mean_abs_icir != null ? ` · |ICIR| ${Number(pred.mean_abs_icir).toFixed(3)}` : ""}
          </p>
          <p className="mt-3 text-[13px] text-ink">{pred.report}</p>
        </article>
      ) : null}

      {demo ? (
        <Card>
          <CardHeader
            title="演示期卡片（已隔离）"
            subtitle="证据来源匹配 alphaflow.demo.*，不计入命中率"
          />
          <div className="px-4 py-3">
            <p className="text-[13px] text-ink">{demo.report}</p>
            <ul className="mt-3 max-h-56 space-y-1 overflow-auto text-[12px] text-muted">
              {(demo.cards || []).map((c: any) => (
                <li key={c.id}>
                  {c.symbol || "—"} · {c.title} · {c.created_by} ·{" "}
                  {c.created_at ? String(c.created_at).slice(0, 16) : ""}
                </li>
              ))}
            </ul>
            <p className="mt-2 text-[11px] text-muted">
              可在「分析卡片」页一键清除演示卡。
            </p>
          </div>
        </Card>
      ) : null}
    </div>
  );
}
