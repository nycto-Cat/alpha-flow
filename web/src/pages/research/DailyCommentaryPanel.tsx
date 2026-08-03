/**
 * Daily AI stock commentary publish panel (WeChat dual-channel).
 */
import { useCallback, useEffect, useRef, useState } from "react";
import { Badge, Banner, Button, Card, Drawer, Table, TBody, TD, TH, THead, TR } from "../../components/ui";
import { Pagination, readStoredPageSize } from "../../components/Pagination";
import { formatCnDateTime } from "../../lib/dataAsOf";

type PublishRun = {
  id: string;
  pub_date: string;
  status: string;
  publish_mode: string | null;
  title: string | null;
  error: string | null;
  created_at: string | null;
  updated_at: string | null;
};

type RunDetail = PublishRun & {
  article_md?: string | null;
  article_html?: string | null;
};

type ConfigStatus = {
  wechat_appid_configured: boolean;
  wechat_appsecret_configured: boolean;
  publish_mode: string;
  browser_session_valid: boolean;
  ready_api: boolean;
  ready_browser: boolean;
  auto_publish: boolean;
  auto_publish_source: "web" | "env" | "default" | "override";
};

type LoginPollState = "idle" | "pending" | "success" | "timeout" | "error";

const LOGIN_POLL_MS = 2000;
const LOGIN_POLL_MAX_MS = 300_000;

function sourceLabel(source: ConfigStatus["auto_publish_source"] | undefined): string {
  switch (source) {
    case "web":
      return "Web 配置";
    case "env":
      return ".env 默认";
    case "default":
      return "系统默认（关）";
    default:
      return "—";
  }
}

function statusBadge(status: string) {
  switch (status) {
    case "published":
      return <Badge tone="up">已发布</Badge>;
    case "drafted":
      return <Badge tone="fresh">已存草稿</Badge>;
    case "failed":
      return <Badge tone="down">失败</Badge>;
    case "pending":
      return <Badge tone="muted">待处理</Badge>;
    default:
      return <Badge tone="accent">{status}</Badge>;
  }
}

function modeBadge(mode: string | null) {
  if (!mode) return <span className="text-muted">—</span>;
  if (mode === "api") return <Badge tone="accent">API</Badge>;
  if (mode === "browser") return <Badge tone="fresh">浏览器</Badge>;
  return <Badge tone="muted">{mode}</Badge>;
}

function parseValidationErrors(error: string | null | undefined): string[] {
  if (!error) return [];
  const body = error.replace(/^\[[^\]]+\]\s*/, "");
  return body
    .split(/\s*\|\s*修订后:\s*|\s*;\s*/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function SessionIndicator({ valid }: { valid: boolean | null }) {
  if (valid === null) {
    return <span className="text-[12px] text-muted">登录态 …</span>;
  }
  return (
    <span className="flex items-center gap-1.5 text-[12px] text-ink">
      <span
        className={["inline-block h-2 w-2 rounded-full", valid ? "bg-fresh" : "bg-up"].join(" ")}
        aria-hidden
      />
      {valid ? "有效" : "已失效"}
    </span>
  );
}

export function DailyCommentaryPanel() {
  const [runs, setRuns] = useState<PublishRun[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(readStoredPageSize);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [config, setConfig] = useState<ConfigStatus | null>(null);
  const [previewId, setPreviewId] = useState<string | null>(null);
  const [previewDetail, setPreviewDetail] = useState<RunDetail | null>(null);
  const [shots, setShots] = useState<{ name: string; url: string }[]>([]);
  const [busy, setBusy] = useState(false);
  const [savingToggle, setSavingToggle] = useState(false);
  const [loginPolling, setLoginPolling] = useState(false);
  const [loginState, setLoginState] = useState<LoginPollState>("idle");
  const [loginDetail, setLoginDetail] = useState<string | null>(null);
  const [sessionValid, setSessionValid] = useState<boolean | null>(null);
  const loginPollStartedRef = useRef<number | null>(null);

  const loadSessionStatus = useCallback(async () => {
    const res = await fetch("/api/publish/wechat-login/status");
    if (!res.ok) return;
    const data = (await res.json()) as { session_valid?: boolean };
    setSessionValid(Boolean(data.session_valid));
  }, []);

  const loadConfig = useCallback(async () => {
    const res = await fetch("/api/publish/config");
    if (res.ok) setConfig(await res.json());
  }, []);

  const loadRuns = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const res = await fetch(`/api/publish/runs?page=${page}&page_size=${pageSize}`);
      if (!res.ok) throw new Error(await res.text());
      const data = await res.json();
      setRuns(data.items || []);
      setTotal(data.total || 0);
    } catch (e) {
      setError(e instanceof Error ? e.message : "加载失败");
    } finally {
      setLoading(false);
    }
  }, [page, pageSize]);

  useEffect(() => {
    void loadConfig();
    void loadSessionStatus();
  }, [loadConfig, loadSessionStatus]);

  useEffect(() => {
    void loadRuns();
  }, [loadRuns]);

  useEffect(() => {
    if (!loginPolling) return;

    let cancelled = false;

    const poll = async () => {
      try {
        const res = await fetch("/api/publish/wechat-login/status");
        if (!res.ok || cancelled) return;
        const data = (await res.json()) as {
          state?: LoginPollState;
          detail?: string;
          session_valid?: boolean;
        };
        const state = (data.state || "idle") as LoginPollState;
        setLoginState(state);
        setLoginDetail(data.detail || null);
        setSessionValid(Boolean(data.session_valid));

        if (state === "success") {
          setLoginPolling(false);
          await loadConfig();
          await loadSessionStatus();
          return;
        }
        if (state === "timeout" || state === "error") {
          setLoginPolling(false);
          return;
        }

        const started = loginPollStartedRef.current;
        if (started != null && Date.now() - started >= LOGIN_POLL_MAX_MS) {
          setLoginPolling(false);
          setLoginState("timeout");
          setLoginDetail("轮询超时（5 分钟），请重试");
        }
      } catch {
        /* keep polling until timeout */
      }
    };

    void poll();
    const timer = window.setInterval(() => void poll(), LOGIN_POLL_MS);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [loginPolling, loadConfig, loadSessionStatus]);

  const confirmOverwriteIfToday = (): boolean => {
    const today = new Date().toISOString().slice(0, 10);
    const hasToday = runs.some((r) => r.pub_date === today);
    if (hasToday && !window.confirm("今日已有记录，确认覆盖并重新生成？")) return false;
    return true;
  };

  const runNow = async (publishOverride?: 0 | 1) => {
    if (!confirmOverwriteIfToday()) return;
    const today = new Date().toISOString().slice(0, 10);
    const hasToday = runs.some((r) => r.pub_date === today);
    setBusy(true);
    try {
      const params = new URLSearchParams();
      if (hasToday) params.set("overwrite", "1");
      if (publishOverride !== undefined) params.set("publish", String(publishOverride));
      const qs = params.toString() ? `?${params.toString()}` : "";
      const res = await fetch(`/api/publish/run-now${qs}`, { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || data.error || "触发失败");
      await loadRuns();
    } catch (e) {
      setError(e instanceof Error ? e.message : "触发失败");
    } finally {
      setBusy(false);
    }
  };

  const setAutoPublish = async (enabled: boolean) => {
    setSavingToggle(true);
    setError(null);
    try {
      const res = await fetch("/api/publish/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ auto_publish: enabled }),
      });
      if (!res.ok) throw new Error(await res.text());
      setConfig(await res.json());
    } catch (e) {
      setError(e instanceof Error ? e.message : "保存开关失败");
    } finally {
      setSavingToggle(false);
    }
  };

  const retry = async (id: string) => {
    setBusy(true);
    try {
      const res = await fetch(`/api/publish/runs/${id}/retry`, { method: "POST" });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || "重试失败");
      await loadRuns();
    } catch (e) {
      setError(e instanceof Error ? e.message : "重试失败");
    } finally {
      setBusy(false);
    }
  };

  const openPreview = async (id: string) => {
    setPreviewId(id);
    setPreviewDetail(null);
    setShots([]);
    const [detailRes, shotsRes] = await Promise.all([
      fetch(`/api/publish/runs/${id}`),
      fetch(`/api/publish/runs/${id}/shots`),
    ]);
    if (detailRes.ok) {
      setPreviewDetail(await detailRes.json());
    }
    if (shotsRes.ok) {
      const s = await shotsRes.json();
      setShots(s.shots || []);
    }
  };

  const copyHtml = async () => {
    const html = previewDetail?.article_html;
    if (!html) return;
    await navigator.clipboard.writeText(html);
  };

  const copyMd = async () => {
    const md = previewDetail?.article_md;
    if (!md) return;
    await navigator.clipboard.writeText(md);
  };

  const wechatLogin = async () => {
    setBusy(true);
    setError(null);
    setLoginDetail(null);
    setLoginState("idle");
    try {
      const res = await fetch("/api/publish/wechat-login/start", { method: "POST" });
      const data = await res.json();
      if (!data.ok) throw new Error(data.error || "启动扫码失败");
      loginPollStartedRef.current = Date.now();
      setLoginPolling(true);
      setLoginState("pending");
    } catch (e) {
      setError(e instanceof Error ? e.message : "启动扫码失败");
    } finally {
      setBusy(false);
    }
  };

  const configBanner = () => {
    if (!config) return null;
    const missingCreds = !config.ready_api && !config.ready_browser;
    if (missingCreds) {
      return (
        <Banner tone="warn">
          <span>
            公众号凭证未配置或浏览器未登录。请在 .env 填写 WECHAT_APPID/SECRET（认证号 API），或使用下方「重新登录扫码」（浏览器模式）。
          </span>
        </Banner>
      );
    }
    if (
      (config.publish_mode === "browser" || config.publish_mode === "auto") &&
      !config.browser_session_valid
    ) {
      return (
        <Banner tone="warn">
          <span>浏览器登录态失效，请使用下方「重新登录扫码」。</span>
        </Banner>
      );
    }
    return null;
  };

  const autoPublish = config?.auto_publish ?? false;
  const modeText = autoPublish ? "草稿 + 自动发布" : "仅存草稿";

  const previewHtml = previewDetail?.article_html?.trim() || "";
  const previewMd = previewDetail?.article_md?.trim() || "";
  const validationErrors = parseValidationErrors(previewDetail?.error);
  const showHtmlPreview = previewHtml.length > 0;
  const showMdFallback = !showHtmlPreview && previewMd.length > 0;

  return (
    <div className="flex flex-col gap-4">
      {configBanner()}
      {loginPolling ? (
        <Banner tone="warn">
          <span>请在弹出的浏览器窗口中扫码登录公众号</span>
        </Banner>
      ) : null}
      {loginState === "success" ? (
        <Banner tone="fresh">
          <span>登录成功，浏览器会话已更新</span>
        </Banner>
      ) : null}
      {loginState === "timeout" || loginState === "error" ? (
        <Banner tone="up">
          <span>{loginDetail || (loginState === "timeout" ? "扫码超时" : "扫码失败")}</span>
        </Banner>
      ) : null}
      {error ? (
        <Banner tone="warn">
          <div className="flex flex-col gap-1">
            <span>{error}</span>
            {error.includes("无看多预测") ? (
              <span className="text-[12px] text-muted">提示：当日预测每晚 19:00 生成</span>
            ) : null}
          </div>
        </Banner>
      ) : null}

      <Card className="p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="space-y-2">
            <div className="flex flex-wrap items-center gap-3">
              <label className="flex items-center gap-2 text-[13px] text-ink">
                <input
                  type="checkbox"
                  checked={autoPublish}
                  disabled={savingToggle || !config}
                  onChange={(e) => void setAutoPublish(e.target.checked)}
                />
                自动发布
              </label>
              <Badge tone={autoPublish ? "up" : "muted"}>{modeText}</Badge>
              <span className="text-[12px] text-muted">
                生效来源：{sourceLabel(config?.auto_publish_source)}
              </span>
            </div>
            <p className="text-[12px] text-muted">
              模式：{config?.publish_mode || "auto"} · API {config?.ready_api ? "就绪" : "未就绪"} · 浏览器{" "}
              {config?.browser_session_valid ? "已登录" : "未登录"}
            </p>
          </div>
          <div className="flex flex-wrap items-center gap-2">
            <SessionIndicator valid={sessionValid} />
            <Button
              size="sm"
              variant="secondary"
              onClick={() => void wechatLogin()}
              disabled={busy || loginPolling}
            >
              {loginPolling ? "等待扫码…" : "重新登录扫码"}
            </Button>
            <Button onClick={() => void runNow()} disabled={busy || loading}>
              生成今日股评
            </Button>
            <Button variant="secondary" onClick={() => void runNow(0)} disabled={busy || loading}>
              仅生成草稿
            </Button>
          </div>
        </div>
      </Card>

      <Card className="overflow-hidden">
        <Table>
          <THead>
            <TR>
              <TH>日期</TH>
              <TH>标题</TH>
              <TH>通道</TH>
              <TH>状态</TH>
              <TH>更新时间</TH>
              <TH>操作</TH>
            </TR>
          </THead>
          <TBody>
            {runs.map((r) => (
              <TR key={r.id}>
                <TD>{r.pub_date}</TD>
                <TD className="max-w-[240px] truncate">{r.title || "—"}</TD>
                <TD>{modeBadge(r.publish_mode)}</TD>
                <TD>{statusBadge(r.status)}</TD>
                <TD>{formatCnDateTime(r.updated_at)}</TD>
                <TD>
                  <div className="flex flex-wrap gap-2">
                    <Button size="sm" variant="ghost" onClick={() => void openPreview(r.id)}>
                      预览
                    </Button>
                    {r.status === "failed" || r.status === "drafted" ? (
                      <Button size="sm" variant="ghost" onClick={() => void retry(r.id)} disabled={busy}>
                        重试
                      </Button>
                    ) : null}
                  </div>
                </TD>
              </TR>
            ))}
            {!loading && runs.length === 0 ? (
              <TR>
                <TD colSpan={6} className="text-center text-muted">
                  暂无发布记录
                </TD>
              </TR>
            ) : null}
          </TBody>
        </Table>
        <Pagination
          page={page}
          pageSize={pageSize}
          total={total}
          onPageChange={setPage}
          onPageSizeChange={(n) => {
            setPageSize(n);
            setPage(1);
          }}
        />
      </Card>

      <Drawer
        open={!!previewId}
        title={showMdFallback ? "股评原稿预览" : "股评 HTML 预览"}
        onClose={() => setPreviewId(null)}
        width={720}
      >
        <div className="flex flex-col gap-3">
          <div className="flex gap-2">
            {showHtmlPreview ? (
              <Button size="sm" onClick={() => void copyHtml()}>
                复制 HTML
              </Button>
            ) : null}
            {showMdFallback ? (
              <Button size="sm" onClick={() => void copyMd()}>
                复制 Markdown
              </Button>
            ) : null}
          </div>
          {shots.length > 0 ? (
            <div className="text-[12px] text-muted">
              截图：
              {shots.map((s) => (
                <a key={s.url} href={s.url} target="_blank" rel="noreferrer" className="ml-2 text-accent">
                  {s.name}
                </a>
              ))}
            </div>
          ) : null}
          {showHtmlPreview ? (
            <iframe
              title="preview"
              className="h-[70vh] w-full rounded border border-line bg-white"
              srcDoc={previewHtml}
              sandbox="allow-same-origin"
            />
          ) : null}
          {showMdFallback ? (
            <>
              <Banner tone="warn">
                <span>校验未通过，以下为未排版原稿</span>
              </Banner>
              {validationErrors.length > 0 ? (
                <div className="rounded border border-line bg-panel p-3">
                  <p className="mb-2 text-[12px] font-semibold text-ink">校验错误</p>
                  <ul className="list-disc space-y-1 pl-4 text-[12px] text-muted">
                    {validationErrors.map((msg) => (
                      <li key={msg}>{msg}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
              <pre className="max-h-[60vh] overflow-auto rounded border border-line bg-elevated p-3 text-[12px] leading-relaxed text-ink whitespace-pre-wrap">
                {previewMd}
              </pre>
            </>
          ) : null}
          {!showHtmlPreview && !showMdFallback ? (
            <p className="text-[13px] text-muted">暂无内容</p>
          ) : null}
        </div>
      </Drawer>
    </div>
  );
}
