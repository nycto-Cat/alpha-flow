import { useCallback, useEffect, useState } from "react";
import { Badge, Banner, Button, Card, CardHeader } from "../components/ui";
import { formatDataAsOf } from "../lib/dataAsOf";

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

function needsQlibUpdate(p: PluginItem): boolean {
  if (p.name !== "qlib_bridge") return false;
  const st = (p.freshness?.status || "").toLowerCase();
  if (st === "stale" || st === "down") return true;
  const detail = p.freshness?.detail || "";
  return detail.includes("请跑 qlib") || detail.includes("落后");
}

export function PluginsPage() {
  const [items, setItems] = useState<PluginItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [healthMsg, setHealthMsg] = useState<Record<string, string>>({});
  const [qlibUpdating, setQlibUpdating] = useState(false);
  const [qlibUpdateMsg, setQlibUpdateMsg] = useState<string | null>(null);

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

  const runQlibUpdate = async () => {
    setQlibUpdating(true);
    setQlibUpdateMsg(null);
    setError(null);
    try {
      const res = await fetch("/api/plugins/qlib_bridge/update", { method: "POST" });
      const raw = await res.text();
      let data: {
        ok?: boolean;
        skipped?: boolean;
        message?: string;
        detail?: string;
      } = {};
      try {
        data = raw ? (JSON.parse(raw) as typeof data) : {};
      } catch {
        data = {};
      }
      if (!res.ok) {
        throw new Error(
          typeof data.detail === "string" ? data.detail : raw.slice(0, 200) || "更新失败",
        );
      }
      const msg = String(data.message || (data.ok ? "更新完成" : "更新失败"));
      setQlibUpdateMsg(
        data.ok || data.skipped ? `数据更新：${msg}` : `数据更新失败：${msg}`,
      );
      await load();
    } finally {
      setQlibUpdating(false);
    }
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
                            ? ` · ${formatDataAsOf(p.freshness.last_data_asof)}`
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
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <Button
                        size="sm"
                        variant="secondary"
                        onClick={() =>
                          void runHealth(p.name).catch((e: Error) => setError(e.message))
                        }
                      >
                        健康检查
                      </Button>
                      {needsQlibUpdate(p) ? (
                        <Button
                          size="sm"
                          variant="primary"
                          disabled={qlibUpdating}
                          onClick={() =>
                            void runQlibUpdate().catch((e: Error) => setError(e.message))
                          }
                        >
                          {qlibUpdating ? "更新中…" : "跑 qlib 数据更新"}
                        </Button>
                      ) : null}
                      <span className="text-[11px] text-muted">
                        {p.name === "qlib_bridge" && qlibUpdateMsg
                          ? qlibUpdateMsg
                          : healthMsg[p.name] ||
                            (p.health === true
                              ? "上次：通过"
                              : p.health === false
                                ? "上次：未通过"
                                : "")}
                      </span>
                    </div>
                    {p.name === "qlib_bridge" && qlibUpdating ? (
                      <p className="text-[11px] text-muted">
                        增量更新可能需数分钟，请勿重复点击；完成后卡片新鲜度会自动刷新。
                      </p>
                    ) : null}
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
