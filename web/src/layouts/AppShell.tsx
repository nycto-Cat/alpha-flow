import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import {
  NotifyConnectionProvider,
  useNotifyConnection,
} from "../hooks/useNotifyConnection";

const NAV: { to: string; label: string; end?: boolean }[] = [
  { to: "/", label: "工作台", end: true },
  { to: "/stocks", label: "行情" },
  { to: "/stocks?tab=capital", label: "资金流向" },
  { to: "/tags", label: "标签" },
  { to: "/chat", label: "会话" },
  { to: "/roles", label: "角色" },
  { to: "/memory", label: "记忆" },
  { to: "/research", label: "研究" },
  { to: "/paper", label: "模拟盘" },
  { to: "/plugins", label: "插件" },
  { to: "/jobs", label: "任务" },
  { to: "/logs", label: "日志" },
  { to: "/settings", label: "设置" },
];

type FreshCat = {
  category: string;
  label: string;
  status: string;
  age_minutes: number | null;
  last_data_asof?: string | null;
  detail?: string | null;
};

export function AppShell() {
  return (
    <NotifyConnectionProvider>
      <AppShellInner />
    </NotifyConnectionProvider>
  );
}

function AppShellInner() {
  const location = useLocation();
  const isChat = location.pathname.startsWith("/chat");
  const { connected, status } = useNotifyConnection();
  const [fresh, setFresh] = useState<FreshCat[]>([]);

  useEffect(() => {
    const load = () =>
      void fetch("/api/freshness")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (d?.categories) setFresh(d.categories);
        })
        .catch(() => undefined);
    load();
    const t = window.setInterval(load, 60_000);
    return () => window.clearInterval(t);
  }, []);

  const connTitle =
    status === "connected"
      ? "通知通道已连接"
      : status === "connecting"
        ? "通知通道连接中…"
        : "通知通道已断开，正在重连";

  return (
    <div className="flex h-full min-h-0 bg-base text-ink">
      <aside className="flex w-[var(--sidebar-width)] shrink-0 flex-col border-r border-line bg-panel">
        <div className="flex h-[var(--topbar-height)] items-center gap-2 border-b border-line px-4">
          <span
            className={[
              "inline-block h-2 w-2 shrink-0 rounded-full",
              connected ? "bg-fresh" : "bg-down-source",
              status === "connecting" ? "animate-pulse" : "",
            ].join(" ")}
            title={connTitle}
            aria-label={connTitle}
            role="status"
          />
          <span className="text-[15px] font-semibold tracking-wide text-ink">AlphaFlow</span>
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 p-3" aria-label="主导航">
          {NAV.map((item) => {
            const [path, qs] = item.to.split("?");
            const wantTab = qs ? new URLSearchParams(qs).get("tab") : null;
            const curTab = new URLSearchParams(location.search).get("tab");
            const active =
              item.end
                ? location.pathname === path
                : path === "/stocks"
                  ? location.pathname === "/stocks" &&
                    (wantTab === "capital" ? curTab === "capital" : curTab !== "capital")
                  : location.pathname === path || location.pathname.startsWith(`${path}/`);
            const cls = [
              "rounded-[8px] px-3 py-2 text-[13px] transition-colors duration-150",
              active
                ? "bg-elevated text-accent"
                : "text-muted hover:bg-elevated/60 hover:text-ink",
            ].join(" ");
            // Query-string targets: use Link so only one sidebar item is aria-current
            if (path === "/stocks") {
              return (
                <Link
                  key={item.to}
                  to={item.to}
                  className={cls}
                  aria-current={active ? "page" : undefined}
                >
                  {item.label}
                </Link>
              );
            }
            return (
              <NavLink
                key={item.to}
                to={item.to}
                end={item.end}
                className={({ isActive }) =>
                  [
                    "rounded-[8px] px-3 py-2 text-[13px] transition-colors duration-150",
                    isActive
                      ? "bg-elevated text-accent"
                      : "text-muted hover:bg-elevated/60 hover:text-ink",
                  ].join(" ")
                }
              >
                {item.label}
              </NavLink>
            );
          })}
        </nav>
        <p className="border-t border-line px-4 py-3 text-[11px] text-muted">
          研究辅助 · 非荐股工具
        </p>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        {!isChat ? (
          <header className="flex h-[var(--topbar-height)] items-center justify-between border-b border-line bg-panel px-5">
            <div className="flex flex-wrap items-center gap-3 text-[12px] text-muted">
              <span className="uppercase tracking-[0.05em]">数据新鲜度</span>
              {(fresh.length
                ? fresh
                : [
                    { category: "quote", label: "行情", status: "muted", age_minutes: null },
                    { category: "news", label: "资讯", status: "muted", age_minutes: null },
                    {
                      category: "announcement",
                      label: "公告",
                      status: "muted",
                      age_minutes: null,
                    },
                    {
                      category: "fundamental",
                      label: "基本面",
                      status: "muted",
                      age_minutes: null,
                    },
                    {
                      category: "compute",
                      label: "研究数据",
                      status: "muted",
                      age_minutes: null,
                    },
                  ]
              ).map((c) => (
                <Link
                  key={c.category}
                  to={`/freshness?category=${encodeURIComponent(c.category)}`}
                  className="inline-flex items-center gap-1.5 hover:text-ink"
                  title={`${c.label}新鲜度详情`}
                >
                  <FreshDot
                    label={c.label}
                    tone={
                      c.status === "fresh"
                        ? "fresh"
                        : c.status === "stale"
                          ? "stale"
                          : c.status === "down"
                            ? "down-source"
                            : "muted"
                    }
                    age={c.age_minutes}
                    dataAsOf={c.last_data_asof}
                    tradingDay={c.category === "compute"}
                    detail={c.detail}
                  />
                </Link>
              ))}
            </div>
            <span className="font-num text-[12px] text-muted">M6</span>
          </header>
        ) : null}
        <main
          className={
            isChat
              ? "min-h-0 flex-1 overflow-hidden"
              : "min-h-0 flex-1 overflow-auto p-5"
          }
        >
          <Outlet />
        </main>
      </div>
    </div>
  );
}

function FreshDot({
  label,
  tone,
  age,
  dataAsOf,
  tradingDay,
  detail,
}: {
  label: string;
  tone: "fresh" | "stale" | "down-source" | "muted";
  age?: number | null;
  dataAsOf?: string | null;
  tradingDay?: boolean;
  detail?: string | null;
}) {
  const color =
    tone === "fresh"
      ? "bg-fresh"
      : tone === "stale"
        ? "bg-stale"
        : tone === "down-source"
          ? "bg-down-source"
          : "bg-muted";
  const ageText =
    tradingDay || age == null ? "" : age < 1 ? " · 刚刚" : ` · ${Math.round(age)} 分钟前`;
  let asofText = "";
  if (dataAsOf) {
    const d = new Date(dataAsOf);
    if (!Number.isNaN(d.getTime())) {
      const mm = String(d.getMonth() + 1).padStart(2, "0");
      const dd = String(d.getDate()).padStart(2, "0");
      if (tradingDay) {
        // Calendar coverage date — no clock time (bars are day-level)
        asofText =
          tone === "fresh"
            ? " · 截至最近交易日"
            : ` · 截至 ${mm}-${dd}`;
      } else {
        const hh = String(d.getHours()).padStart(2, "0");
        const mi = String(d.getMinutes()).padStart(2, "0");
        asofText = ` · 截至 ${mm}-${dd} ${hh}:${mi}`;
      }
    }
  } else if (tradingDay && tone === "fresh") {
    asofText = " · 截至最近交易日";
  }
  const tip = detail || dataAsOf || undefined;
  return (
    <span className="inline-flex items-center gap-1.5" title={tip}>
      <span className={`h-1.5 w-1.5 rounded-full ${color}`} aria-hidden />
      {label}
      <span className="font-num text-[11px] opacity-80">
        {asofText || ageText}
      </span>
    </span>
  );
}
