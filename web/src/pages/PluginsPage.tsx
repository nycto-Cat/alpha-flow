import { useCallback, useEffect, useState } from "react";
import { Badge, Banner, Button, Card, CardHeader } from "../components/ui";

type PluginItem = {
  name: string;
  version: string;
  category: string;
  description: string;
  status: "active" | "stub" | "planned";
  env_keys: string[];
  missing_env: string[];
  health: boolean | null;
  freshness: {
    status: string;
    last_success_at?: string | null;
    last_data_asof?: string | null;
    detail?: string;
  };
  tools: { name: string; description: string }[];
};

const CAT_LABEL: Record<string, string> = {
  data: "数据",
  news: "资讯",
  compute: "计算",
  execution: "执行",
  notify: "通知",
};

const STATUS_TONE: Record<string, "fresh" | "warn" | "muted" | "info"> = {
  active: "fresh",
  stub: "warn",
  planned: "muted",
};

export function PluginsPage() {
  const [items, setItems] = useState<PluginItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [healthMsg, setHealthMsg] = useState<Record<string, string>>({});

  const load = useCallback(async () => {
    const res = await fetch("/api/plugins");
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setItems(data.items || []);
  }, []);

  useEffect(() => {
    void load().catch((e: Error) => setError(e.message));
  }, [load]);

  const runHealth = async (name: string) => {
    const res = await fetch(`/api/plugins/${name}/healthcheck`, { method: "POST" });
    if (!res.ok) throw new Error(await res.text());
    const data = await res.json();
    setHealthMsg((m) => ({
      ...m,
      [name]: data.ok ? "健康检查通过" : `失败：${data.error || "unhealthy"}`,
    }));
    await load();
  };

  const grouped = items.reduce<Record<string, PluginItem[]>>((acc, it) => {
    (acc[it.category] ||= []).push(it);
    return acc;
  }, {});

  return (
    <div className="w-full space-y-5">
      <div>
        <h1 className="text-page font-semibold text-ink">插件</h1>
        <p className="mt-1 text-[13px] text-muted">
          数据来自运行时插件注册表（GET /api/plugins）；active 可调用，stub/planned 展示配置与新鲜度。
        </p>
      </div>

      {error ? (
        <Banner tone="up">
          <span>{error}</span>
        </Banner>
      ) : null}

      {Object.keys(CAT_LABEL).map((cat) => {
        const list = grouped[cat] || [];
        if (!list.length) return null;
        return (
          <section key={cat} className="space-y-3">
            <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
              {CAT_LABEL[cat]}
            </h2>
            <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
              {list.map((p) => (
                <Card key={p.name} className="flex flex-col p-0">
                  <CardHeader
                    title={p.name}
                    subtitle={p.description}
                    action={<Badge tone={STATUS_TONE[p.status] || "muted"}>{p.status}</Badge>}
                  />
                  <div className="space-y-3 px-4 py-3 text-[13px]">
                    <p className="text-[12px] text-muted">
                      v{p.version} · 工具 {p.tools.length}
                    </p>
                    <div>
                      <p className="text-[11px] uppercase tracking-wide text-muted">.env 配置</p>
                      {p.env_keys.length === 0 ? (
                        <p className="mt-1 text-muted">无需额外配置</p>
                      ) : (
                        <ul className="mt-1 space-y-0.5 font-mono text-[12px]">
                          {p.env_keys.map((k) => {
                            const miss = p.missing_env.includes(k);
                            return (
                              <li key={k} className={miss ? "text-up" : "text-fresh"}>
                                {k}
                                {miss ? "（缺失）" : ""}
                              </li>
                            );
                          })}
                        </ul>
                      )}
                    </div>
                    <div>
                      <p className="text-[11px] uppercase tracking-wide text-muted">新鲜度</p>
                      <p className="mt-1 text-[12px] text-ink">
                        状态 {p.freshness?.status || "—"}
                        {p.name === "qlib_bridge" && p.freshness?.status === "fresh"
                          ? " · 截至最近交易日"
                          : p.freshness?.last_data_asof
                            ? ` · 截至 ${String(p.freshness.last_data_asof).slice(0, 10)}`
                            : ""}
                      </p>
                      <p
                        className={[
                          "text-[11px]",
                          p.name === "qlib_bridge" ? "text-accent" : "text-muted",
                        ].join(" ")}
                      >
                        {p.freshness?.detail}
                      </p>
                    </div>
                    <div className="flex items-center gap-2 pt-1">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() =>
                          void runHealth(p.name).catch((e: Error) => setError(e.message))
                        }
                      >
                        健康检查
                      </Button>
                      <span className="text-[11px] text-muted">
                        {healthMsg[p.name] ||
                          (p.health === true
                            ? "上次：通过"
                            : p.health === false
                              ? "上次：未通过"
                              : "")}
                      </span>
                    </div>
                  </div>
                </Card>
              ))}
            </div>
          </section>
        );
      })}
    </div>
  );
}
