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
    <div className="mx-auto max-w-4xl space-y-6">
      <div>
        <h1 className="text-page font-semibold text-ink">设置</h1>
        <p className="mt-1 text-[13px] text-muted">外观与本地偏好；主题即时生效并写入本机。</p>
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
          <Button
            variant="secondary"
            size="sm"
            onClick={() => selectTheme("gold")}
            disabled={theme === "gold"}
          >
            恢复默认暗金
          </Button>
        </div>
      </Card>
    </div>
  );
}
