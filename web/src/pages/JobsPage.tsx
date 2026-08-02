import { useCallback, useEffect, useRef, useState } from "react";
import { Badge, Banner, Button, Drawer } from "../components/ui";
import { Table, TBody, TD, TH, THead, TR } from "../components/ui/Table";
import { formatCnDateTime } from "../lib/dataAsOf";

type PushMode = "new_session" | "job_session" | "timeline_only";

type JobProgress = {
  stage: string;
  pct?: number | null;
  at?: string | null;
  run_id?: string | null;
};

type JobItem = {
  id: string;
  name: string;
  cron: string;
  role_id: string;
  prompt: string;
  handler?: string;
  enabled: boolean;
  builtin: boolean;
  push_mode: PushMode;
  last_status: string | null;
  last_run_at: string | null;
  next_run_at: string | null;
  last_error: string | null;
  progress?: JobProgress | null;
};

type RunItem = {
  run_id: string;
  started_at: string | null;
  finished_at: string | null;
  terminal: string;
  last_stage: string | null;
  pct: number | null;
  log_rows: number;
};

type LogItem = {
  id: string;
  job_id: string;
  run_id: string | null;
  status: string;
  message: string;
  detail?: Record<string, unknown>;
  created_at: string | null;
};

function isCardReviewJob(job: JobItem): boolean {
  return job.handler === "card_review" || job.id === "builtin_card_review";
}

const CRON_PRESETS = [
  { label: "每分钟（测试）", value: "*/1 * * * *" },
  { label: "每小时", value: "0 * * * *" },
  { label: "开盘前 08:30", value: "30 8 * * mon-fri" },
  { label: "收盘后 15:30", value: "30 15 * * mon-fri" },
  { label: "每日 18:00", value: "0 18 * * *" },
];

const PUSH_MODE_OPTIONS: { value: PushMode; label: string; hint: string }[] = [
  {
    value: "job_session",
    label: "专属会话追加（推荐高频）",
    hint: "同一任务固定一个会话，推送消息追加进去，避免刷爆会话列表",
  },
  {
    value: "new_session",
    label: "每次新建会话",
    hint: "每次推送新建独立会话——适合开盘前简报、收盘复盘等低频高价值任务",
  },
  {
    value: "timeline_only",
    label: "仅时间线通知",
    hint: "只发 ProactiveMessage，不建聊天会话——适合新鲜度巡检、新闻抓取等状态类任务",
  },
];

const PUSH_BADGE: Record<PushMode, string> = {
  job_session: "专属会话",
  new_session: "新建会话",
  timeline_only: "仅时间线",
};

const TERMINAL_TONE = (t: string): "fresh" | "info" | "up" | "muted" => {
  if (t === "ok" || t === "pushed") return "fresh";
  if (t === "running") return "info";
  if (t === "error" || t === "blocked") return "up";
  return "muted";
};

type FormState = {
  name: string;
  cron: string;
  role_id: string;
  prompt: string;
  push_mode: PushMode;
};

const emptyForm = (): FormState => ({
  name: "",
  cron: "*/1 * * * *",
  role_id: "strategy_manager",
  prompt: "每分钟测试推送：研究辅助心跳。",
  push_mode: "job_session",
});

const POLL_MS = 3000;
const POLL_MAX_MS = 30 * 60 * 1000;

export function JobsPage() {
  const [items, setItems] = useState<JobItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [logs, setLogs] = useState<LogItem[]>([]);
  const [runs, setRuns] = useState<RunItem[]>([]);
  const [logJob, setLogJob] = useState<string | null>(null);
  const [drawer, setDrawer] = useState(false);
  const [editing, setEditing] = useState<JobItem | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm);
  const [liveRunId, setLiveRunId] = useState<string | null>(null);
  const [liveText, setLiveText] = useState("");
  const pollStartedRef = useRef<number | null>(null);

  const load = useCallback(async () => {
    const res = await fetch("/api/jobs");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => setError(e.message));
  }, [load]);

  useEffect(() => {
    const hasRunning = items.some((j) => j.last_status === "running");
    if (!hasRunning) {
      pollStartedRef.current = null;
      return;
    }
    if (pollStartedRef.current === null) {
      pollStartedRef.current = Date.now();
    }
    const elapsed = Date.now() - (pollStartedRef.current ?? Date.now());
    if (elapsed >= POLL_MAX_MS) {
      return;
    }
    const timer = window.setTimeout(() => {
      void load().catch((e: Error) => setError(e.message));
    }, POLL_MS);
    return () => window.clearTimeout(timer);
  }, [items, load]);

  const toggle = async (job: JobItem) => {
    const res = await fetch(`/api/jobs/${job.id}/enable`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !job.enabled }),
    });
    if (!res.ok) throw new Error(await res.text());
    await load();
  };

  const runNow = async (id: string, opts?: { reviewAgain?: boolean }) => {
    setError(null);
    pollStartedRef.current = Date.now();
    setItems((prev) =>
      prev.map((j) =>
        j.id === id
          ? { ...j, last_status: "running", last_error: null, last_run_at: new Date().toISOString() }
          : j,
      ),
    );
    const qs = opts?.reviewAgain ? "?review_again=true" : "";
    const res = await fetch(`/api/jobs/${id}/run${qs}`, { method: "POST" });
    const raw = await res.text();
    let data: { ok?: boolean; error?: string; detail?: string; skipped?: boolean } = {};
    try {
      data = raw ? (JSON.parse(raw) as typeof data) : {};
    } catch {
      throw new Error(raw.slice(0, 240) || `HTTP ${res.status}`);
    }
    if (!res.ok) {
      const detail = data.detail || data.error;
      throw new Error(typeof detail === "string" ? detail : raw.slice(0, 240) || `HTTP ${res.status}`);
    }
    if (data.ok === false && data.error) {
      setError(data.error);
    }
    await load();
  };

  const forceCardReview = async (id: string) => {
    const ok = window.confirm("将重写全部非演示卡片的回检结果，确认强制全量重检？");
    if (!ok) return;
    await runNow(id, { reviewAgain: true });
  };

  const refreshLogDrawer = useCallback(async (id: string) => {
    const [runsRes, logsRes] = await Promise.all([
      fetch(`/api/jobs/${id}/runs`),
      fetch(`/api/jobs/${id}/logs?limit=200`),
    ]);
    if (!runsRes.ok) throw new Error(await runsRes.text());
    if (!logsRes.ok) throw new Error(await logsRes.text());
    setRuns(((await runsRes.json()).items || []) as RunItem[]);
    setLogs(((await logsRes.json()).items || []) as LogItem[]);
  }, []);

  const openLogs = async (id: string) => {
    setLogJob(id);
    setLiveRunId(null);
    setLiveText("");
    await refreshLogDrawer(id);
  };

  useEffect(() => {
    if (!logJob || !liveRunId) return;
    let cancelled = false;
    let offset = 0;

    const run = runs.find((r) => r.run_id === liveRunId);
    const terminal = run?.terminal ?? "running";

    const tick = async () => {
      if (cancelled || !logJob) return;
      try {
        const res = await fetch(
          `/api/jobs/${logJob}/runs/${liveRunId}/log?offset=${offset}`,
        );
        if (!res.ok) return;
        const data = (await res.json()) as {
          text?: string;
          next_offset?: number;
        };
        if (data.text) {
          setLiveText((prev) => prev + data.text);
        }
        if (typeof data.next_offset === "number") {
          offset = data.next_offset;
        }
      } catch {
        /* ignore tail errors */
      }
    };

    void tick();
    if (terminal === "running") {
      const timer = window.setInterval(() => void tick(), POLL_MS);
      return () => {
        cancelled = true;
        window.clearInterval(timer);
      };
    }
    return () => {
      cancelled = true;
    };
  }, [logJob, liveRunId, runs]);

  useEffect(() => {
    if (!logJob) return;
    const hasRunningRun = runs.some((r) => r.terminal === "running");
    if (!hasRunningRun) return;
    const timer = window.setInterval(() => {
      void refreshLogDrawer(logJob).catch(() => undefined);
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [logJob, runs, refreshLogDrawer]);

  const openCreate = () => {
    setEditing(null);
    setForm(emptyForm());
    setDrawer(true);
  };

  const openEdit = (job: JobItem) => {
    setEditing(job);
    setForm({
      name: job.name,
      cron: job.cron,
      role_id: job.role_id,
      prompt: job.prompt,
      push_mode: job.push_mode || "job_session",
    });
    setDrawer(true);
  };

  const save = async () => {
    if (editing) {
      const res = await fetch(`/api/jobs/${editing.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: editing.builtin ? undefined : form.name,
          cron: editing.builtin ? undefined : form.cron,
          role_id: editing.builtin ? undefined : form.role_id,
          prompt: editing.builtin ? undefined : form.prompt,
          push_mode: form.push_mode,
        }),
      });
      if (!res.ok) throw new Error(await res.text());
    } else {
      const res = await fetch("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(form),
      });
      if (!res.ok) throw new Error(await res.text());
    }
    setDrawer(false);
    setEditing(null);
    await load();
  };

  const toggleLiveLog = (runId: string) => {
    if (liveRunId === runId) {
      setLiveRunId(null);
      setLiveText("");
      return;
    }
    setLiveRunId(runId);
    setLiveText("");
  };

  const legacyLogs = logs.filter((l) => !l.run_id);
  const logsByRun = (runId: string) => logs.filter((l) => l.run_id === runId);

  const pushHint = PUSH_MODE_OPTIONS.find((o) => o.value === form.push_mode)?.hint;

  return (
    <div className="w-full space-y-4">
      <div className="flex items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">任务</h1>
          <p className="mt-1 text-[13px] text-muted">
            APScheduler + PostgreSQL jobstore；产出经风控门禁后按推送方式路由。
          </p>
        </div>
        <Button onClick={openCreate}>新建任务</Button>
      </div>

      {error ? (
        <Banner tone="up">
          <span>{error}</span>
        </Banner>
      ) : null}

      <div className="rounded-[8px] border border-line bg-panel">
        <Table>
          <THead>
            <TR>
              <TH>任务</TH>
              <TH>Cron</TH>
              <TH>推送</TH>
              <TH>下次执行</TH>
              <TH>上次状态</TH>
              <TH>启用</TH>
              <TH>操作</TH>
            </TR>
          </THead>
          <TBody>
            {items.map((j) => (
              <TR key={j.id}>
                <TD>
                  <div className="flex items-center gap-2">
                    <span>{j.name}</span>
                    {j.builtin ? <Badge>内置</Badge> : null}
                  </div>
                  <p className="text-[11px] text-muted">{j.role_id}</p>
                </TD>
                <TD mono className="text-[12px]">
                  {j.cron}
                </TD>
                <TD>
                  <Badge tone="muted">{PUSH_BADGE[j.push_mode] || j.push_mode}</Badge>
                </TD>
                <TD className="text-[12px] text-muted">
                  {j.next_run_at ? formatCnDateTime(j.next_run_at) : "—"}
                </TD>
                <TD>
                  <Badge
                    tone={
                      j.last_status === "pushed" || j.last_status === "ok"
                        ? "fresh"
                        : j.last_status === "running"
                          ? "info"
                          : j.last_status === "error" || j.last_status === "blocked"
                            ? "up"
                            : "muted"
                    }
                    title={j.last_error || undefined}
                  >
                    {j.last_status || "—"}
                  </Badge>
                  {j.progress ? (
                    <div className="mt-1 max-w-[200px]">
                      <p className="text-[10px] text-info">{j.progress.stage}</p>
                      {j.progress.pct != null ? (
                        <div className="mt-0.5 h-1 rounded bg-elevated">
                          <div
                            className="h-1 rounded bg-accent"
                            style={{ width: `${Math.min(100, Math.max(0, j.progress.pct))}%` }}
                          />
                        </div>
                      ) : null}
                    </div>
                  ) : null}
                  {j.last_status === "error" && j.last_error ? (
                    <p className="mt-0.5 max-w-[180px] truncate text-[10px] text-up" title={j.last_error}>
                      {j.last_error}
                    </p>
                  ) : null}
                </TD>
                <TD>
                  <button
                    type="button"
                    onClick={() => void toggle(j).catch((e: Error) => setError(e.message))}
                    className={[
                      "rounded-full px-2 py-0.5 text-[11px] border transition-colors duration-150",
                      j.enabled
                        ? "border-fresh/40 text-fresh"
                        : "border-line text-muted",
                    ].join(" ")}
                  >
                    {j.enabled ? "ON" : "OFF"}
                  </button>
                </TD>
                <TD>
                  <div className="flex flex-wrap gap-2">
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => void runNow(j.id).catch((e: Error) => setError(e.message))}
                    >
                      立即执行
                    </Button>
                    {isCardReviewJob(j) ? (
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() => void forceCardReview(j.id).catch((e: Error) => setError(e.message))}
                      >
                        强制全量重检
                      </Button>
                    ) : null}
                    <Button size="sm" variant="ghost" onClick={() => openEdit(j)}>
                      编辑
                    </Button>
                    <Button
                      size="sm"
                      variant="ghost"
                      onClick={() => void openLogs(j.id).catch((e: Error) => setError(e.message))}
                    >
                      日志
                    </Button>
                  </div>
                </TD>
              </TR>
            ))}
          </TBody>
        </Table>
      </div>

      <Drawer
        open={drawer}
        onClose={() => {
          setDrawer(false);
          setEditing(null);
        }}
        title={editing ? `编辑任务 · ${editing.name}` : "新建任务"}
      >
        <div className="space-y-3 p-1">
          <label className="block text-[12px] text-muted">
            名称
            <input
              className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink disabled:opacity-60"
              value={form.name}
              disabled={!!editing?.builtin}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />
          </label>
          <label className="block text-[12px] text-muted">
            Cron 表达式
            <input
              className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 font-mono text-ink disabled:opacity-60"
              value={form.cron}
              disabled={!!editing?.builtin}
              onChange={(e) => setForm({ ...form, cron: e.target.value })}
            />
          </label>
          {!editing?.builtin ? (
            <div className="flex flex-wrap gap-1">
              {CRON_PRESETS.map((p) => (
                <button
                  key={p.value}
                  type="button"
                  className="rounded-[4px] border border-line px-2 py-0.5 text-[11px] text-muted hover:text-ink"
                  onClick={() => setForm({ ...form, cron: p.value })}
                >
                  {p.label}
                </button>
              ))}
            </div>
          ) : null}
          <label className="block text-[12px] text-muted">
            绑定角色
            <select
              className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink disabled:opacity-60"
              value={form.role_id}
              disabled={!!editing?.builtin}
              onChange={(e) => setForm({ ...form, role_id: e.target.value })}
            >
              {[
                "strategy_manager",
                "data_analyst",
                "risk_officer",
                "sentiment_monitor",
                "quant_researcher",
              ].map((r) => (
                <option key={r} value={r}>
                  {r}
                </option>
              ))}
            </select>
          </label>
          <label className="block text-[12px] text-muted">
            推送方式
            <select
              className="mt-1 w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink"
              value={form.push_mode}
              onChange={(e) =>
                setForm({ ...form, push_mode: e.target.value as PushMode })
              }
            >
              {PUSH_MODE_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </select>
          </label>
          {pushHint ? <p className="text-[11px] leading-relaxed text-muted">{pushHint}</p> : null}
          <label className="block text-[12px] text-muted">
            提示词
            <textarea
              className="mt-1 min-h-[100px] w-full rounded-[6px] border border-line bg-base px-2 py-1.5 text-ink disabled:opacity-60"
              value={form.prompt}
              disabled={!!editing?.builtin}
              onChange={(e) => setForm({ ...form, prompt: e.target.value })}
            />
          </label>
          <Button
            onClick={() => void save().catch((e: Error) => setError(e.message))}
            disabled={!form.name.trim()}
          >
            {editing ? "保存" : "创建并调度"}
          </Button>
        </div>
      </Drawer>

      <Drawer
        open={!!logJob}
        onClose={() => {
          setLogJob(null);
          setLiveRunId(null);
          setLiveText("");
        }}
        title={`执行日志 · ${logJob || ""}`}
      >
        <div className="space-y-3 text-[12px]">
          {runs.length === 0 && legacyLogs.length === 0 ? (
            <p className="text-muted">暂无日志</p>
          ) : null}
          {runs.map((run) => (
            <div key={run.run_id} className="rounded-[6px] border border-line bg-base px-3 py-2">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <Badge tone={TERMINAL_TONE(run.terminal)}>{run.terminal}</Badge>
                  <span className="font-mono text-[10px] text-muted">{run.run_id}</span>
                </div>
                <Button size="sm" variant="ghost" onClick={() => toggleLiveLog(run.run_id)}>
                  {liveRunId === run.run_id ? "收起实时日志" : "实时日志"}
                </Button>
              </div>
              <p className="mt-1 text-[11px] text-muted">
                {run.started_at ? formatCnDateTime(run.started_at) : "—"}
                {" → "}
                {run.finished_at ? formatCnDateTime(run.finished_at) : "—"}
                {run.last_stage ? ` · ${run.last_stage}` : ""}
                {run.pct != null ? ` (${run.pct}%)` : ""}
              </p>
              {liveRunId === run.run_id ? (
                <pre className="mt-2 max-h-[320px] overflow-auto whitespace-pre-wrap font-mono text-[11px] text-ink">
                  {liveText || "（等待日志…）"}
                </pre>
              ) : null}
              <ul className="mt-2 space-y-1 border-t border-line pt-2">
                {logsByRun(run.run_id).map((l) => (
                  <li key={l.id} className="rounded-[4px] bg-panel px-2 py-1">
                    <div className="flex justify-between gap-2">
                      <Badge tone={l.status === "blocked" ? "up" : "fresh"}>{l.status}</Badge>
                      <span className="text-muted">{formatCnDateTime(l.created_at)}</span>
                    </div>
                    <p className="mt-0.5 text-ink">{l.message}</p>
                  </li>
                ))}
              </ul>
            </div>
          ))}
          {legacyLogs.length > 0 ? (
            <div className="rounded-[6px] border border-line bg-base px-3 py-2">
              <p className="mb-2 text-[11px] font-medium text-muted">历史（未分组）</p>
              <ul className="space-y-1">
                {legacyLogs.map((l) => (
                  <li key={l.id} className="rounded-[4px] bg-panel px-2 py-1">
                    <div className="flex justify-between gap-2">
                      <Badge tone={l.status === "blocked" ? "up" : "fresh"}>{l.status}</Badge>
                      <span className="text-muted">{formatCnDateTime(l.created_at)}</span>
                    </div>
                    <p className="mt-0.5 text-ink">{l.message}</p>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}
        </div>
      </Drawer>
    </div>
  );
}
