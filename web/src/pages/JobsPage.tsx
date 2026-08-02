import { useCallback, useEffect, useState } from "react";
import { Badge, Banner, Button, Drawer } from "../components/ui";
import { Table, TBody, TD, TH, THead, TR } from "../components/ui/Table";
import { formatCnDateTime } from "../lib/dataAsOf";

type PushMode = "new_session" | "job_session" | "timeline_only";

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

export function JobsPage() {
  const [items, setItems] = useState<JobItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [logs, setLogs] = useState<any[]>([]);
  const [logJob, setLogJob] = useState<string | null>(null);
  const [drawer, setDrawer] = useState(false);
  const [editing, setEditing] = useState<JobItem | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm);
  const [monitors, setMonitors] = useState<any[]>([]);
  const [recoveryIssues, setRecoveryIssues] = useState<any[]>([]);

  const load = useCallback(async () => {
    const res = await fetch("/api/jobs");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  const loadMonitors = useCallback(async () => {
    const res = await fetch("/api/monitors?limit=30");
    if (res.ok) {
      const data = await res.json();
      setMonitors(data.items || []);
    }
  }, []);

  const loadRecovery = useCallback(async () => {
    const res = await fetch("/api/recovery-issues?status=open");
    if (res.ok) {
      const data = await res.json();
      setRecoveryIssues(data.items || []);
    }
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => setError(e.message));
    void loadMonitors();
    void loadRecovery();
    const t = window.setInterval(() => {
      void loadMonitors();
      void loadRecovery();
    }, 60_000);
    return () => window.clearInterval(t);
  }, [load, loadMonitors, loadRecovery]);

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
    // Optimistic: show running immediately (previous status stays until this)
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
    // Poll a few times — publish/append_run_log may finish just after response
    await load();
    for (const ms of [800, 1600, 3200]) {
      await new Promise((r) => window.setTimeout(r, ms));
      await load();
      const row = (await fetch("/api/jobs").then((r) => r.json())).items?.find(
        (j: JobItem) => j.id === id,
      );
      if (row && row.last_status && row.last_status !== "running") break;
    }
  };

  const forceCardReview = async (id: string) => {
    const ok = window.confirm("将重写全部非演示卡片的回检结果，确认强制全量重检？");
    if (!ok) return;
    await runNow(id, { reviewAgain: true });
  };

  const openLogs = async (id: string) => {
    setLogJob(id);
    const res = await fetch(`/api/jobs/${id}/logs`);
    if (!res.ok) throw new Error(await res.text());
    setLogs((await res.json()).items || []);
  };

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

      {recoveryIssues.length > 0 ? (
        <div className="rounded-[8px] border border-warn/40 bg-warn/5 p-4 space-y-3">
          <h2 className="text-[13px] font-semibold text-ink">恢复中心</h2>
          <p className="text-[12px] text-muted">open 状态的 recovery_issues — 持久/升级失败需人工处理</p>
          <Table>
            <THead>
              <TR>
                <TH>来源任务</TH>
                <TH>分类</TH>
                <TH>错误摘要</TH>
                <TH>时间</TH>
                <TH>操作</TH>
              </TR>
            </THead>
            <TBody>
              {recoveryIssues.map((iss) => (
                <TR key={iss.id}>
                  <TD className="text-[12px]">{iss.source_task}</TD>
                  <TD>
                    <Badge tone={iss.escalated ? "up" : "warn"}>
                      {iss.failure_class}
                      {iss.escalated ? " ↑" : ""}
                    </Badge>
                  </TD>
                  <TD className="max-w-[280px] truncate text-[12px]" title={iss.error_summary}>
                    {iss.error_summary}
                  </TD>
                  <TD className="text-[12px] text-muted">
                    {iss.created_at ? formatCnDateTime(iss.created_at) : "—"}
                  </TD>
                  <TD>
                    <div className="flex gap-2">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() =>
                          void fetch(`/api/recovery-issues/${iss.id}/retry`, { method: "POST" })
                            .then(() => loadRecovery())
                            .catch((e: Error) => setError(e.message))
                        }
                      >
                        立即重试
                      </Button>
                      <Button
                        size="sm"
                        variant="ghost"
                        onClick={() =>
                          void fetch(`/api/recovery-issues/${iss.id}/done`, { method: "POST" })
                            .then(() => loadRecovery())
                            .catch((e: Error) => setError(e.message))
                        }
                      >
                        标记 done
                      </Button>
                    </div>
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
      ) : null}

      {monitors.length > 0 ? (
        <div className="rounded-[8px] border border-line bg-panel p-4 space-y-3">
          <h2 className="text-[13px] font-semibold text-ink">Monitor 监测</h2>
          <Table>
            <THead>
              <TR>
                <TH>名称</TH>
                <TH>类型</TH>
                <TH>状态</TH>
                <TH>次数</TH>
                <TH>下次检查</TH>
              </TR>
            </THead>
            <TBody>
              {monitors.slice(0, 15).map((m) => (
                <TR key={m.id}>
                  <TD className="text-[12px]">{m.name}</TD>
                  <TD className="text-[12px] text-muted">{m.check_type}</TD>
                  <TD>
                    <Badge
                      tone={
                        m.status === "done"
                          ? "fresh"
                          : m.status === "active"
                            ? "info"
                            : "warn"
                      }
                    >
                      {m.status}
                    </Badge>
                  </TD>
                  <TD className="font-num text-[12px]">
                    {m.attempts}/{m.max_attempts}
                  </TD>
                  <TD className="text-[12px] text-muted">
                    {m.next_check_at ? formatCnDateTime(m.next_check_at) : "—"}
                  </TD>
                </TR>
              ))}
            </TBody>
          </Table>
        </div>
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

      <Drawer open={!!logJob} onClose={() => setLogJob(null)} title={`执行日志 · ${logJob || ""}`}>
        <ul className="space-y-2 text-[12px]">
          {logs.length === 0 ? <li className="text-muted">暂无日志</li> : null}
          {logs.map((l) => (
            <li key={l.id} className="rounded-[6px] border border-line bg-base px-3 py-2">
              <div className="flex justify-between gap-2">
                <Badge tone={l.status === "blocked" ? "up" : "fresh"}>{l.status}</Badge>
                <span className="text-muted">{formatCnDateTime(l.created_at)}</span>
              </div>
              <p className="mt-1 text-ink">{l.message}</p>
            </li>
          ))}
        </ul>
      </Drawer>
    </div>
  );
}
