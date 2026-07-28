import { useCallback, useEffect, useState, type MouseEvent } from "react";
import { Link } from "react-router-dom";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { Badge, Button, Card, CardHeader, Drawer } from "../../components/ui";
import { Table, TBody, TD, TH, THead, TR } from "../../components/ui/Table";
import { formatCnDateTime, formatCnDateTimeShort } from "../../lib/dataAsOf";

function ReviewMeta({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-[6px] border border-line bg-panel px-2 py-1.5">
      <div className="text-[11px] text-muted">{label}</div>
      <div className="font-mono text-ink">{value}</div>
    </div>
  );
}

export function CardsTab({
  onError,
  focusCardId,
  onClearFocusCard,
}: {
  onError: (e: string | null) => void;
  focusCardId?: string | null;
  onClearFocusCard?: () => void;
}) {
  const [items, setItems] = useState<any[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(() => readStoredPageSize(20));
  const [query, setQuery] = useState("");
  const [detail, setDetail] = useState<any | null>(null);
  const [busy, setBusy] = useState(false);
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const load = useCallback(
    async (search?: string) => {
      const params = new URLSearchParams({
        page: String(page),
        page_size: String(pageSize),
      });
      const raw = (search ?? query).trim();
      if (raw) {
        if (/^[0-9a-f]{4,32}$/i.test(raw) && !/^\d{6}$/.test(raw)) {
          params.set("id", raw.toLowerCase());
        } else if (/^\d{6}$/.test(raw)) {
          params.set("symbol", raw);
        } else {
          params.set("q", raw);
        }
      }
      const res = await fetch(`/api/memory/cards?${params}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setItems(data.items || []);
      setTotal(Number(data.total ?? data.count ?? 0));
      return (data.items || []) as any[];
    },
    [query, page, pageSize],
  );

  useEffect(() => {
    void load("").catch((e: Error) => onError(e.message));
  }, [load, onError]);

  useEffect(() => {
    if (!focusCardId) return;
    let cancelled = false;
    const openFocus = async () => {
      try {
        const pref = focusCardId.toLowerCase();
        const params = new URLSearchParams({ limit: "20", id: pref });
        const res = await fetch(`/api/memory/cards?${params}`);
        if (!res.ok) throw new Error(await res.text());
        const data = await res.json();
        const found = (data.items || []) as any[];
        const card =
          found.find((c) => String(c.id || "").toLowerCase() === pref) ||
          found.find((c) => String(c.id || "").toLowerCase().startsWith(pref)) ||
          found[0] ||
          null;
        if (cancelled || !card) return;
        setItems((prev) => {
          if (prev.some((x) => x.id === card.id)) return prev;
          return [card, ...prev];
        });
        setDetail(card);
      } catch (e) {
        if (!cancelled) onError(e instanceof Error ? e.message : String(e));
      }
    };
    void openFocus();
    return () => {
      cancelled = true;
    };
  }, [focusCardId, onError]);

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

  const copyId = async (id: string, e: MouseEvent) => {
    e.stopPropagation();
    try {
      await navigator.clipboard.writeText(id);
      setCopiedId(id);
      window.setTimeout(() => setCopiedId((cur) => (cur === id ? null : cur)), 1500);
    } catch {
      onError("复制失败");
    }
  };

  const closeDrawer = () => {
    setDetail(null);
    onClearFocusCard?.();
  };

  const rr = detail?.review_result || {};
  const confNote = String(detail?.confidence_note || detail?.meta?.confidence_note || "");

  return (
    <>
      <Card>
        <CardHeader
          title="分析卡片"
          subtitle="按 ID 前缀 / 股票代码 / 标题检索；点击行打开详情抽屉"
          action={
            <div className="flex flex-wrap gap-2">
              <Button
                size="sm"
                variant="secondary"
                disabled={busy}
                onClick={() => void scanDemo().catch((e: Error) => onError(e.message))}
              >
                扫描演示污染
              </Button>
              <Button
                size="sm"
                variant="secondary"
                disabled={busy}
                onClick={() => void clearDemo().catch((e: Error) => onError(e.message))}
              >
                清除演示卡
              </Button>
              <Button
                size="sm"
                disabled={busy}
                onClick={() => void reviewAgain().catch((e: Error) => onError(e.message))}
              >
                {busy ? "处理中…" : "重跑回检"}
              </Button>
            </div>
          }
        />
        <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
          <input
            className="min-w-[220px] flex-1 rounded-[6px] border border-line bg-base px-2.5 py-1.5 text-[13px] text-ink"
            placeholder="搜索：卡片 ID 前缀 / 股票代码 / 标题关键词"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter") {
                void load(query).catch((err: Error) => onError(err.message));
              }
            }}
          />
          <Button
            size="sm"
            variant="secondary"
            onClick={() => void load(query).catch((e: Error) => onError(e.message))}
          >
            搜索
          </Button>
          {query.trim() ? (
            <Button
              size="sm"
              variant="ghost"
              onClick={() => {
                setQuery("");
                void load("").catch((e: Error) => onError(e.message));
              }}
            >
              清除
            </Button>
          ) : null}
        </div>
        <p className="px-4 py-2 text-[11px] leading-relaxed text-muted">
          置信度 0–1；T+1 由综合分、排名与历史 |ICIR| 合成。点击 ID 前 8 位可复制完整 ID。
        </p>
        <Table>
          <THead>
            <TR>
              <TH>ID</TH>
              <TH>标的</TH>
              <TH>名称</TH>
              <TH>标题</TH>
              <TH>观点</TH>
              <TH>置信度</TH>
              <TH>产出角色</TH>
              <TH>时效</TH>
              <TH>回检</TH>
            </TR>
          </THead>
          <TBody>
            {items.length === 0 ? (
              <TR>
                <TD className="text-muted" colSpan={9}>
                  {query.trim() ? "无匹配卡片。" : "尚无卡片。完成一轮对话后将自动入库。"}
                </TD>
              </TR>
            ) : null}
            {items.map((c) => {
              const rowNote = String(c.confidence_note || c.meta?.confidence_note || "");
              return (
                <TR
                  key={c.id}
                  className={[
                    "cursor-pointer",
                    c.demo_polluted ? "opacity-60" : "",
                    detail?.id === c.id ? "bg-elevated/50" : "",
                  ]
                    .filter(Boolean)
                    .join(" ")}
                  onClick={() => setDetail(c)}
                >
                  <TD mono>
                    <button
                      type="button"
                      className="rounded-[4px] border border-transparent px-1 py-0.5 text-accent hover:border-line hover:bg-elevated"
                      title={copiedId === c.id ? "已复制完整 ID" : `复制完整 ID：${c.id}`}
                      onClick={(e) => void copyId(String(c.id), e)}
                    >
                      {String(c.id || "").slice(0, 8)}
                    </button>
                  </TD>
                  <TD mono>
                    {c.symbol ? (
                      <Link
                        className="text-accent hover:underline"
                        to={`/stock/${encodeURIComponent(c.symbol)}`}
                        onClick={(e) => e.stopPropagation()}
                      >
                        {c.symbol}
                      </Link>
                    ) : (
                      "—"
                    )}
                  </TD>
                  <TD>{c.name || c.meta?.name || "—"}</TD>
                  <TD className="max-w-[180px] truncate text-[13px]">{c.title || "—"}</TD>
                  <TD>{c.view}</TD>
                  <TD mono title={rowNote || undefined}>
                    <span className="inline-flex flex-col gap-0.5">
                      <span>{Number(c.confidence || 0).toFixed(2)}</span>
                      {rowNote ? (
                        <span className="max-w-[140px] truncate font-sans text-[10px] font-normal text-muted">
                          {rowNote}
                        </span>
                      ) : null}
                    </span>
                  </TD>
                  <TD>{c.created_by}</TD>
                  <TD className="text-muted text-[12px]">
                    {formatCnDateTimeShort(c.expires_at)}
                  </TD>
                  <TD>{hitBadge(c)}</TD>
                </TR>
              );
            })}
          </TBody>
        </Table>
        <Pagination
          total={total}
          page={page}
          pageSize={pageSize}
          onPageChange={setPage}
          onPageSizeChange={(n) => {
            setPageSize(n);
            setPage(1);
          }}
        />
      </Card>

      <Drawer
        open={!!detail}
        onClose={closeDrawer}
        title={detail ? `卡片 · ${String(detail.id).slice(0, 8)}` : "卡片详情"}
        width={520}
      >
        {detail ? (
          <div className="space-y-4 p-1 text-[13px]">
            <div>
              <p className="text-[15px] font-semibold text-ink">{detail.title || "—"}</p>
              <p className="mt-1 break-all font-mono text-[11px] text-muted">{detail.id}</p>
            </div>
            <div className="grid gap-2 sm:grid-cols-2">
              <ReviewMeta label="观点" value={String(detail.view || "—")} />
              <ReviewMeta
                label="置信度"
                value={`${Number(detail.confidence || 0).toFixed(2)}${
                  confNote ? ` · ${confNote}` : ""
                }`}
              />
              <ReviewMeta label="创建角色" value={String(detail.created_by || "—")} />
              <ReviewMeta
                label="标的"
                value={
                  detail.symbol
                    ? `${detail.symbol}${
                        detail.name || detail.meta?.name
                          ? ` ${detail.name || detail.meta?.name}`
                          : ""
                      }`
                    : "—"
                }
              />
              <ReviewMeta
                label="创建时间"
                value={formatCnDateTime(detail.created_at)}
              />
              <ReviewMeta
                label="到期时间"
                value={formatCnDateTime(detail.expires_at)}
              />
            </div>
            {detail.demo_polluted ? (
              <p className="text-warn">演示期卡片（已隔离），不计入命中率。</p>
            ) : null}
            <div>
              <p className="mb-1 text-[12px] text-muted">完整证据链</p>
              <ul className="max-h-56 space-y-1.5 overflow-auto rounded-[6px] border border-line bg-base px-3 py-2">
                {(detail.evidence || []).length === 0 ? (
                  <li className="text-muted">无证据</li>
                ) : (
                  (detail.evidence as string[]).map((ev, i) => (
                    <li key={i} className="whitespace-pre-wrap text-[12px] text-ink">
                      {ev}
                    </li>
                  ))
                )}
              </ul>
            </div>
            <div>
              <p className="mb-1 text-[12px] text-muted">回检结果</p>
              {rr && (rr.baseline_price != null || rr.reason || rr.verdict) ? (
                <div className="space-y-2">
                  <div className="grid gap-2 sm:grid-cols-2">
                    <ReviewMeta
                      label="命中判定"
                      value={
                        rr.verdict ||
                        (detail.hit == null ? "—" : detail.hit ? "hit" : "miss")
                      }
                    />
                    <ReviewMeta
                      label="区间涨跌幅"
                      value={
                        rr.pct_change_pct != null
                          ? `${Number(rr.pct_change_pct).toFixed(2)}%`
                          : rr.pct_change != null
                            ? `${(Number(rr.pct_change) * 100).toFixed(2)}%`
                            : "—"
                      }
                    />
                    <ReviewMeta
                      label="基准价 / 日期"
                      value={`${rr.baseline_price ?? "—"} @ ${rr.baseline_date ?? "—"}`}
                    />
                    <ReviewMeta
                      label="回检价 / 日期"
                      value={`${rr.review_price ?? "—"} @ ${rr.review_date ?? "—"}`}
                    />
                  </div>
                  {rr.reason || rr.note ? (
                    <p className="text-ink">理由：{rr.reason || rr.note}</p>
                  ) : null}
                  {rr.baseline_source ? (
                    <p className="text-[12px] text-muted">
                      基准来源 {rr.baseline_source} · 回检来源{" "}
                      {rr.review_source || "stock_daily.close"}
                    </p>
                  ) : null}
                </div>
              ) : (
                <p className="text-muted">尚无回检结果。到期后自动回检，或点击「重跑回检」。</p>
              )}
            </div>
          </div>
        ) : null}
      </Drawer>
    </>
  );
}
