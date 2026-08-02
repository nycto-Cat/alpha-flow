import { useEffect, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { Button } from "../components/ui";
import {
  NotifyConnectionProvider,
  useNotifyConnection,
} from "../hooks/useNotifyConnection";
import { formatCnDate, formatDataAsOf } from "../lib/dataAsOf";

/** Labels must match each page's <h1> title. */
const NAV: { to: string; label: string; end?: boolean }[] = [
  { to: "/", label: "工作台", end: true },
  { to: "/stocks", label: "行情中心" },
  { to: "/market/heatmap", label: "行情图块" },
  { to: "/tags", label: "标签管理" },
  { to: "/chat", label: "会话" },
  { to: "/roles", label: "角色" },
  { to: "/memory", label: "记忆与知识库" },
  { to: "/research", label: "研究验证" },
  { to: "/paper", label: "模拟盘持仓" },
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
  const [budgetPaused, setBudgetPaused] = useState(false);
  const [budgetResuming, setBudgetResuming] = useState(false);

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

  useEffect(() => {
    const loadBudget = () =>
      void fetch("/api/system/llm-budget")
        .then((r) => (r.ok ? r.json() : null))
        .then((d) => {
          if (d) setBudgetPaused(Boolean(d.paused && !d.manual_override));
        })
        .catch(() => undefined);
    loadBudget();
    const t = window.setInterval(loadBudget, 60_000);
    return () => window.clearInterval(t);
  }, []);

  const resumeBudget = async () => {
    setBudgetResuming(true);
    try {
      const res = await fetch("/api/system/llm-budget/resume", { method: "POST" });
      if (res.ok) {
        const d = await res.json();
        setBudgetPaused(Boolean(d.paused && !d.manual_override));
      }
    } finally {
      setBudgetResuming(false);
    }
  };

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
          {NAV.map((item) => (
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
          ))}
        </nav>
        <p className="border-t border-line px-4 py-3 text-[11px] text-muted">
          研究辅助 · 非荐股工具
        </p>
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        {budgetPaused ? (
          <div className="flex flex-wrap items-center justify-center gap-3 border-b border-warn/40 bg-warn/10 px-4 py-2 text-[13px] text-warn">
            <span>
              LLM 预算已达硬阈，挖掘 / 会诊 / LLM 回放已暂停
            </span>
            <Button
              variant="secondary"
              size="sm"
              disabled={budgetResuming}
              onClick={() => void resumeBudget()}
            >
              解除暂停
            </Button>
          </div>
        ) : null}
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
    if (tradingDay) {
      asofText =
        tone === "fresh"
          ? " · 截至最近交易日"
          : ` · 截至 ${formatCnDate(dataAsOf).slice(5)}`;
    } else {
      asofText = ` · ${formatDataAsOf(dataAsOf)}`;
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
