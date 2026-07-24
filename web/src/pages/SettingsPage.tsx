import { useEffect, useState } from "react";
import { Badge, Button, Card, CardHeader } from "../components/ui";
import {
  applyTheme,
  DARK_THEME_IDS,
  getStoredTheme,
  LIGHT_THEME_IDS,
  THEME_PRESETS,
  type ThemeId,
} from "../styles/theme";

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

export function SettingsPage() {
  const [theme, setTheme] = useState<ThemeId>(() => getStoredTheme());
  const [demoTools, setDemoTools] = useState<boolean | null>(null);
  const [healthStatus, setHealthStatus] = useState<string | null>(null);

  useEffect(() => {
    void fetch("/api/health")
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
        <p className="mt-1 text-[13px] text-muted">外观、研究窗口与本地偏好；主题即时生效并写入本机。</p>
      </div>

      <section className="space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
            外观
          </h2>
          <Badge tone="muted">10 套</Badge>
        </div>
        <p className="text-[13px] text-muted">
          6 深色 + 4 浅色。涨跌红绿全主题固定；切换后图表立即跟随。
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

      <Card className="hover:border-line">
        <CardHeader title="数据源" subtitle="只读 · 来自 /api/health" />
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
          <Button variant="secondary" size="sm" onClick={() => selectTheme("gold")}>
            恢复默认主题
          </Button>
        </div>
      </Card>
    </div>
  );
}
