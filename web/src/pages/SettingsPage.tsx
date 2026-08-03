import { useEffect, useMemo, useState } from "react";
import { Badge, Button, Card, CardHeader, Table, TBody, TD, TH, THead, TR } from "../components/ui";
import { formatCnDateTimeShort } from "../lib/dataAsOf";
import {
  applyTheme,
  DARK_THEME_IDS,
  getStoredTheme,
  LIGHT_THEME_IDS,
  THEME_PRESETS,
  type ThemeId,
} from "../styles/theme";

type RssFeed = {
  name: string;
  url: string;
  category: string;
  enabled: boolean;
};

type FeedStatus = {
  status?: string;
  last_success_at?: string | null;
  consecutive_failures?: number;
  last_error?: string | null;
};

type RecommendedFeed = RssFeed & { kind?: string };

function ThemeCard({
  id,
  active,
  onSelect,
}: {
  id: ThemeId;
  active: boolean;
  onSelect: (id: ThemeId) => void;
}) {
  const preset = THEME_PRESETS[id];
  return (
    <button
      type="button"
      onClick={() => onSelect(id)}
      className={[
        "rounded-[8px] border p-3 text-left transition-colors duration-150",
        active ? "border-accent bg-elevated" : "border-line bg-panel hover:border-accent-dim",
      ].join(" ")}
    >
      <div className="mb-2 flex h-7 overflow-hidden rounded-[4px] border border-line">
        {preset.palette.map((c) => (
          <span key={c} className="flex-1" style={{ backgroundColor: c }} aria-hidden />
        ))}
      </div>
      <div className="flex items-center justify-between gap-2">
        <span className="text-[13px] font-medium text-ink">{preset.label}</span>
        <span
          className="h-2.5 w-2.5 shrink-0 rounded-sm border border-line"
          style={{ backgroundColor: preset.swatch }}
          aria-hidden
        />
      </div>
      <p className="mt-1 text-[11px] text-muted">{preset.description}</p>
      {active ? (
        <p className="mt-1.5 text-[11px] text-accent">当前使用</p>
      ) : (
        <p className="mt-1.5 text-[11px] text-muted">点击切换</p>
      )}
    </button>
  );
}

function PublishSettingsCard() {
  const [autoPublish, setAutoPublish] = useState(false);
  const [source, setSource] = useState<string>("default");
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/publish/config")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        const data = await r.json();
        setAutoPublish(Boolean(data.auto_publish));
        setSource(String(data.auto_publish_source || "default"));
      })
      .catch((e: Error) => setErr(e.message));
  }, []);

  const save = async () => {
    setSaving(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await fetch("/api/publish/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ auto_publish: autoPublish }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setAutoPublish(Boolean(data.auto_publish));
      setSource(String(data.auto_publish_source || "web"));
      setMsg("已保存；下次手动触发或定时任务将按新模式执行（无需重启）");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const sourceHint = (() => {
    switch (source) {
      case "web":
        return "当前生效：Web 配置";
      case "env":
        return "当前生效：.env WECHAT_AUTO_PUBLISH";
      default:
        return "当前生效：系统默认（关）";
    }
  })();

  return (
    <Card>
      <CardHeader
        title="公众号发布"
        subtitle="WECHAT_AUTO_PUBLISH（.env 默认）与 publish.auto_publish（PG）合并；Web 优先"
      />
      <div className="space-y-3 px-4 py-4 text-[13px]">
        <p className="text-muted">
          关：流水线存草稿即成功；开：存草稿后继续发表。定时任务 builtin_daily_commentary（19:30，依赖 19:00 T+1 预测）同样读取此开关。
        </p>
        <label className="flex items-center gap-2 text-ink">
          <input
            type="checkbox"
            checked={autoPublish}
            onChange={(e) => setAutoPublish(e.target.checked)}
          />
          自动发布股评
        </label>
        <p className="text-[12px] text-muted">{sourceHint}</p>
        {msg ? <p className="text-[12px] text-fresh">{msg}</p> : null}
        {err ? <p className="text-[12px] text-up">{err}</p> : null}
        <div className="flex justify-end">
          <Button size="sm" disabled={saving} onClick={() => void save()}>
            {saving ? "保存中…" : "保存"}
          </Button>
        </div>
      </div>
    </Card>
  );
}

function TradingConsultCard() {
  const [consultEnabled, setConsultEnabled] = useState(true);
  const [consultTopN, setConsultTopN] = useState(10);
  const [envEnabled, setEnvEnabled] = useState<boolean | null>(null);
  const [envTopN, setEnvTopN] = useState<number | null>(null);
  const [resolved, setResolved] = useState<{ skipped?: boolean; skipped_reason?: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/settings/trading/consult")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        const data = await r.json();
        const v = data.value || {};
        setConsultEnabled(Boolean(v.consult_enabled ?? true));
        setConsultTopN(Number(v.consult_top_n) || 10);
        const res = data.resolved || {};
        setEnvEnabled(res.env_consult_enabled ?? null);
        setEnvTopN(res.env_consult_top_n ?? null);
        setResolved(res);
      })
      .catch((e: Error) => setErr(e.message));
  }, []);

  const save = async () => {
    setSaving(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await fetch("/api/settings/trading/consult", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          consult_enabled: consultEnabled,
          consult_top_n: consultTopN,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setResolved(data.resolved || null);
      setMsg("已保存；下次 auto_trade 会诊将按新配置执行（env 关闭时仍硬跳过）");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <CardHeader
        title="专家会诊"
        subtitle="CONSULT_ENABLED / CONSULT_TOP_N（.env）与 trading.auto 合并；env 关闭时任务 skipped"
      />
      <div className="space-y-3 px-4 py-4 text-[13px]">
        {envEnabled === false ? (
          <p className="rounded border border-warn/40 bg-warn/10 px-3 py-2 text-[12px] text-warn">
            .env 中 CONSULT_ENABLED=false，会诊整体跳过（skipped）；改 .env 为 true 并重启 API 后恢复。
          </p>
        ) : null}
        <div className="flex flex-wrap items-center gap-4">
          <label className="flex items-center gap-2 text-ink">
            <input
              type="checkbox"
              checked={consultEnabled}
              disabled={envEnabled === false}
              onChange={(e) => setConsultEnabled(e.target.checked)}
            />
            启用会诊（UI）
          </label>
          <label className="flex items-center gap-2 text-muted">
            Top-N
            <input
              type="number"
              min={3}
              max={10}
              className="w-16 rounded border border-line bg-panel px-2 py-1 font-mono text-ink"
              value={consultTopN}
              onChange={(e) => setConsultTopN(Number(e.target.value))}
            />
            <span className="text-[11px]">（3–10，默认 10）</span>
          </label>
        </div>
        {envTopN != null ? (
          <p className="text-[12px] text-muted">
            env 默认 Top-N：{envTopN}
            {resolved?.skipped ? ` · 当前 skipped（${resolved.skipped_reason || "—"}）` : " · 当前生效"}
          </p>
        ) : null}
        {msg ? <p className="text-[12px] text-accent">{msg}</p> : null}
        {err ? <p className="text-[12px] text-warn">{err}</p> : null}
        <Button size="sm" disabled={saving} onClick={() => void save()}>
          {saving ? "保存中…" : "保存会诊配置"}
        </Button>
      </div>
    </Card>
  );
}

function ResearchSettingsCard() {
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const [lookbackYears, setLookbackYears] = useState(2);
  const [resolved, setResolved] = useState<{ start?: string; end?: string } | null>(null);
  const [saving, setSaving] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/settings/research/factor-eval-window")
      .then(async (r) => {
        if (!r.ok) throw new Error(await r.text());
        const data = await r.json();
        const v = data.value || {};
        setStart(v.start || "");
        setEnd(v.end || "");
        setLookbackYears(Number(v.lookback_years) || 2);
        setResolved(data.resolved || null);
      })
      .catch((e: Error) => setErr(e.message));
  }, []);

  const save = async () => {
    setSaving(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await fetch("/api/settings/research/factor-eval-window", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          start: start || null,
          end: end || null,
          lookback_years: lookbackYears,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setResolved(data.resolved || null);
      setMsg("已保存，当日 17:00 因子评估 job 将按新窗口执行（无需重启）");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  return (
    <Card>
      <CardHeader title="研究" subtitle="每日因子评估窗口 · 存 PG · 热更新" />
      <div className="space-y-3 px-4 py-4 text-[13px]">
        <p className="text-muted">
          定时任务 builtin_factor_eval（工作日 17:00）读取此处配置，不走 .env。留空起始/结束则按交易日历动态计算。
        </p>
        <div className="grid gap-3 sm:grid-cols-3">
          <label className="space-y-1">
            <span className="text-[11px] text-muted">起始日（可空）</span>
            <input
              type="date"
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={start}
              onChange={(e) => setStart(e.target.value)}
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">结束日（可空=最近交易日）</span>
            <input
              type="date"
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">回看年数（自动时）</span>
            <input
              type="number"
              min={1}
              max={10}
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={lookbackYears}
              onChange={(e) => setLookbackYears(Number(e.target.value) || 2)}
            />
          </label>
        </div>
        {resolved?.start && resolved?.end ? (
          <p className="font-mono text-[12px] text-ink">
            当前解析窗口：{resolved.start} → {resolved.end}
          </p>
        ) : null}
        {msg ? <p className="text-[12px] text-fresh">{msg}</p> : null}
        {err ? <p className="text-[12px] text-up">{err}</p> : null}
        <div className="flex justify-end">
          <Button size="sm" disabled={saving} onClick={() => void save()}>
            {saving ? "保存中…" : "保存"}
          </Button>
        </div>
      </div>
    </Card>
  );
}

function NewsRssSettingsCard() {
  const [rsshubBase, setRsshubBase] = useState("http://127.0.0.1:1200");
  const [perFeedLimit, setPerFeedLimit] = useState(10);
  const [feeds, setFeeds] = useState<RssFeed[]>([]);
  const [recommended, setRecommended] = useState<RecommendedFeed[]>([]);
  const [statuses, setStatuses] = useState<Record<string, FeedStatus>>({});
  const [draftName, setDraftName] = useState("");
  const [draftUrl, setDraftUrl] = useState("");
  const [draftCategory, setDraftCategory] = useState("快讯");
  const [pickRec, setPickRec] = useState("");
  const [saving, setSaving] = useState(false);
  const [testingUrl, setTestingUrl] = useState<string | null>(null);
  const [testMsg, setTestMsg] = useState<Record<string, string>>({});
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = async () => {
    const res = await fetch("/api/settings/news/rss-feeds");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    const v = data.value || {};
    setRsshubBase(String(v.rsshub_base || "http://127.0.0.1:1200"));
    setPerFeedLimit(Number(v.per_feed_limit) || 10);
    setFeeds(
      Array.isArray(v.feeds)
        ? v.feeds.map((f: RssFeed) => ({
            name: String(f.name || ""),
            url: String(f.url || ""),
            category: String(f.category || "快讯"),
            enabled: f.enabled !== false,
          }))
        : [],
    );
    setRecommended(Array.isArray(data.recommended) ? data.recommended : []);
    setStatuses(data.feed_statuses || {});
  };

  useEffect(() => {
    void load().catch((e: Error) => setErr(e.message));
  }, []);

  const existingNames = useMemo(
    () => new Set(feeds.map((f) => f.name.trim().toLowerCase())),
    [feeds],
  );

  const addFeed = (feed: RssFeed) => {
    const name = feed.name.trim();
    if (!name || !feed.url.trim()) {
      setErr("名称与 URL 均必填");
      return;
    }
    if (existingNames.has(name.toLowerCase())) {
      setErr(`已存在同名订阅源：${name}`);
      return;
    }
    setFeeds((prev) => [
      ...prev,
      {
        name,
        url: feed.url.trim(),
        category: (feed.category || "快讯").trim() || "快讯",
        enabled: feed.enabled !== false,
      },
    ]);
    setErr(null);
  };

  const addFromRecommended = () => {
    const rec = recommended.find((r) => r.name === pickRec);
    if (!rec) return;
    addFeed({
      name: rec.name,
      url: rec.url,
      category: rec.category || "快讯",
      enabled: true,
    });
    setPickRec("");
  };

  const save = async () => {
    setSaving(true);
    setErr(null);
    setMsg(null);
    try {
      const res = await fetch("/api/settings/news/rss-feeds", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rsshub_base: rsshubBase,
          per_feed_limit: perFeedLimit,
          feeds,
        }),
      });
      const raw = await res.text();
      let data: { detail?: string; value?: { feeds?: RssFeed[] }; feed_statuses?: Record<string, FeedStatus> } =
        {};
      try {
        data = raw ? JSON.parse(raw) : {};
      } catch {
        data = {};
      }
      if (!res.ok) {
        throw new Error(
          typeof data.detail === "string" ? data.detail : raw.slice(0, 240) || "保存失败",
        );
      }
      if (data.value?.feeds) {
        setFeeds(
          data.value.feeds.map((f) => ({
            name: String(f.name || ""),
            url: String(f.url || ""),
            category: String(f.category || "快讯"),
            enabled: f.enabled !== false,
          })),
        );
      }
      if (data.feed_statuses) setStatuses(data.feed_statuses);
      setMsg("已保存。保存后下一轮抓取自动生效，无需重启服务。");
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e));
    } finally {
      setSaving(false);
    }
  };

  const testUrl = async (url: string, key: string) => {
    setTestingUrl(key);
    setTestMsg((m) => ({ ...m, [key]: "测试中…" }));
    try {
      const res = await fetch("/api/settings/news/rss-feeds/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url }),
      });
      const data = await res.json();
      if (data.ok) {
        setTestMsg((m) => ({
          ...m,
          [key]: `OK · ${data.item_count} 条 · ${data.latency_ms}ms`,
        }));
      } else {
        setTestMsg((m) => ({
          ...m,
          [key]: `失败：${data.error || "未知错误"}`,
        }));
      }
    } catch (e) {
      setTestMsg((m) => ({
        ...m,
        [key]: e instanceof Error ? e.message : String(e),
      }));
    } finally {
      setTestingUrl(null);
    }
  };

  return (
    <Card>
      <CardHeader title="新闻订阅" subtitle="RSS 订阅源 · 存 PG · 热更新" />
      <div className="space-y-3 px-4 py-4 text-[13px]">
        <p className="rounded-[8px] border border-accent/30 bg-elevated/60 px-3 py-2 text-[12px] text-ink">
          保存后下一轮抓取自动生效，无需重启服务。未配置任何源时任务会提示到此添加，不会抓取占位 URL。
        </p>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="space-y-1">
            <span className="text-[11px] text-muted">RSSHub 基址（rsshub_base）</span>
            <input
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 font-mono text-[12px] text-ink"
              value={rsshubBase}
              onChange={(e) => setRsshubBase(e.target.value)}
              placeholder="http://127.0.0.1:1200"
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">每源条数上限（1–50）</span>
            <input
              type="number"
              min={1}
              max={50}
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={perFeedLimit}
              onChange={(e) => setPerFeedLimit(Number(e.target.value) || 10)}
            />
          </label>
        </div>

        <div className="overflow-x-auto rounded-[8px] border border-line">
          <Table>
            <THead>
              <TR>
                <TH>名称</TH>
                <TH>URL</TH>
                <TH>分类</TH>
                <TH>启用</TH>
                <TH>状态</TH>
                <TH>操作</TH>
              </TR>
            </THead>
            <TBody>
              {feeds.length === 0 ? (
                <TR>
                  <TD colSpan={6} className="text-muted">
                    暂无订阅源。可从下方推荐源添加，或手动填写。
                  </TD>
                </TR>
              ) : (
                feeds.map((f, idx) => {
                  const st = statuses[f.name] || {};
                  const streak = Number(st.consecutive_failures || 0);
                  return (
                    <TR key={`${f.name}-${idx}`}>
                      <TD className="whitespace-nowrap font-medium text-ink">{f.name}</TD>
                      <TD>
                        <span className="block max-w-[220px] truncate font-mono text-[11px] text-muted" title={f.url}>
                          {f.url}
                        </span>
                        {testMsg[f.url] ? (
                          <span
                            className={[
                              "mt-0.5 block text-[11px]",
                              testMsg[f.url].startsWith("OK") ? "text-fresh" : "text-up",
                            ].join(" ")}
                          >
                            {testMsg[f.url]}
                          </span>
                        ) : null}
                      </TD>
                      <TD className="whitespace-nowrap">{f.category}</TD>
                      <TD>
                        <input
                          type="checkbox"
                          checked={f.enabled}
                          onChange={(e) =>
                            setFeeds((prev) =>
                              prev.map((x, i) =>
                                i === idx ? { ...x, enabled: e.target.checked } : x,
                              ),
                            )
                          }
                        />
                      </TD>
                      <TD className="text-[11px] text-muted">
                        <div>成功 {formatCnDateTimeShort(st.last_success_at)}</div>
                        <div>
                          连续失败 {streak}
                          {streak >= 3 ? (
                            <span className="text-up"> · 建议检查</span>
                          ) : null}
                        </div>
                        {st.last_error ? (
                          <div className="max-w-[160px] truncate text-up" title={String(st.last_error)}>
                            {String(st.last_error)}
                          </div>
                        ) : null}
                      </TD>
                      <TD>
                        <div className="flex flex-wrap gap-1">
                          <Button
                            size="sm"
                            variant="secondary"
                            disabled={testingUrl === f.url}
                            onClick={() => void testUrl(f.url, f.url)}
                          >
                            测试
                          </Button>
                          <Button
                            size="sm"
                            variant="ghost"
                            onClick={() => setFeeds((prev) => prev.filter((_, i) => i !== idx))}
                          >
                            删除
                          </Button>
                        </div>
                      </TD>
                    </TR>
                  );
                })
              )}
            </TBody>
          </Table>
        </div>

        <div className="grid gap-2 rounded-[8px] border border-line bg-panel p-3 sm:grid-cols-4">
          <label className="space-y-1 sm:col-span-1">
            <span className="text-[11px] text-muted">名称</span>
            <input
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={draftName}
              onChange={(e) => setDraftName(e.target.value)}
              placeholder="中新网财经"
            />
          </label>
          <label className="space-y-1 sm:col-span-2">
            <span className="text-[11px] text-muted">URL</span>
            <input
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 font-mono text-[12px] text-ink"
              value={draftUrl}
              onChange={(e) => setDraftUrl(e.target.value)}
              placeholder="https://..."
            />
          </label>
          <label className="space-y-1">
            <span className="text-[11px] text-muted">分类</span>
            <input
              className="w-full rounded border border-line bg-elevated px-2 py-1.5 text-ink"
              value={draftCategory}
              onChange={(e) => setDraftCategory(e.target.value)}
            />
          </label>
          <div className="flex items-end gap-2 sm:col-span-4">
            <Button
              size="sm"
              variant="secondary"
              onClick={() => {
                addFeed({
                  name: draftName,
                  url: draftUrl,
                  category: draftCategory,
                  enabled: true,
                });
                setDraftName("");
                setDraftUrl("");
                setDraftCategory("快讯");
              }}
            >
              添加订阅源
            </Button>
            <select
              className="min-w-[180px] flex-1 rounded border border-line bg-elevated px-2 py-1.5 text-[12px] text-ink"
              value={pickRec}
              onChange={(e) => setPickRec(e.target.value)}
            >
              <option value="">从推荐源添加…</option>
              {recommended.map((r) => (
                <option key={r.name} value={r.name} disabled={existingNames.has(r.name.toLowerCase())}>
                  {r.name}
                  {r.kind === "rsshub" ? " (RSSHub)" : ""}
                  {existingNames.has(r.name.toLowerCase()) ? " · 已添加" : ""}
                </option>
              ))}
            </select>
            <Button size="sm" variant="secondary" disabled={!pickRec} onClick={addFromRecommended}>
              加入列表
            </Button>
          </div>
        </div>

        {msg ? <p className="text-[12px] text-fresh">{msg}</p> : null}
        {err ? <p className="text-[12px] text-up">{err}</p> : null}
        <div className="flex justify-end">
          <Button size="sm" disabled={saving} onClick={() => void save()}>
            {saving ? "保存中…" : "保存"}
          </Button>
        </div>
      </div>
    </Card>
  );
}

export function SettingsPage() {
  const [theme, setTheme] = useState<ThemeId>(() => getStoredTheme());
  const [demoTools, setDemoTools] = useState<boolean | null>(null);
  const [healthStatus, setHealthStatus] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/health/deps")
      .then(async (r) => {
        const body = await r.json();
        setDemoTools(
          typeof body.demo_tools_enabled === "boolean"
            ? body.demo_tools_enabled
            : Boolean(body.config?.demo_tools),
        );
        setHealthStatus(String(body.status || (r.ok ? "ok" : "degraded")));
      })
      .catch(() => {
        setDemoTools(null);
        setHealthStatus("unreachable");
      });
  }, []);

  const selectTheme = (id: ThemeId) => {
    applyTheme(id);
    setTheme(id);
  };

  return (
    <div className="w-full space-y-6">
      <div>
        <h1 className="text-page font-semibold text-ink">设置</h1>
        <p className="mt-1 text-[13px] text-muted">
          外观、研究窗口、新闻订阅与本地偏好；运行期参数改完即生效，无需重启。
        </p>
      </div>

      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
            外观
          </h2>
          <Badge tone="muted">10 套</Badge>
        </div>
        <p className="text-[13px] text-muted">
          2 深色 + 2 浅色 · 护眼柔和。涨跌红绿全主题固定；切换后图表立即跟随。
        </p>

        <div className="flex items-center gap-2 pt-1">
          <h3 className="text-[12px] font-semibold text-ink">深色</h3>
          <Badge tone="info">Dark</Badge>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {DARK_THEME_IDS.map((id) => (
            <ThemeCard key={id} id={id} active={theme === id} onSelect={selectTheme} />
          ))}
        </div>

        <div className="flex items-center gap-2 pt-3">
          <h3 className="text-[12px] font-semibold text-ink">浅色</h3>
          <Badge tone="fresh">Light</Badge>
        </div>
        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
          {LIGHT_THEME_IDS.map((id) => (
            <ThemeCard key={id} id={id} active={theme === id} onSelect={selectTheme} />
          ))}
        </div>
      </section>

      <ResearchSettingsCard />

      <PublishSettingsCard />

      <TradingConsultCard />

      <NewsRssSettingsCard />

      <Card className="hover:border-line">
        <CardHeader title="数据源" subtitle="只读 · 来自 /api/health/deps" />
        <div className="space-y-3 px-4 py-4 text-[13px]">
          <div className="flex items-center justify-between gap-3">
            <span className="text-muted">服务状态</span>
            <Badge tone={healthStatus === "ok" ? "fresh" : "warn"}>
              {healthStatus || "…"}
            </Badge>
          </div>
          <div className="flex items-center justify-between gap-3">
            <div>
              <p className="text-ink">演示工具 ALPHAFLOW_DEMO_TOOLS</p>
              <p className="mt-0.5 text-[12px] text-muted">
                开启时未覆盖的工具名走 alphaflow.demo.*；akshare 等同名插件优先。
              </p>
            </div>
            {demoTools == null ? (
              <Badge tone="muted">未知</Badge>
            ) : demoTools ? (
              <Badge tone="warn">已开启</Badge>
            ) : (
              <Badge tone="fresh">已关闭</Badge>
            )}
          </div>
          <p className="text-[12px] text-muted">
            修改请编辑服务端 <code className="text-accent">.env</code> 后重启 API。
          </p>
        </div>
      </Card>

      <Card>
        <CardHeader title="其它" />
        <p className="px-4 pb-4 text-[13px] text-muted">
          模型密钥、插件环境变量等请通过服务端 <code className="text-accent">.env</code> 与「插件」页管理。
        </p>
        <div className="border-t border-line px-4 py-3">
          <Button variant="secondary" size="sm" onClick={() => selectTheme("xuan")}>
            恢复默认主题
          </Button>
        </div>
      </Card>
    </div>
  );
}
