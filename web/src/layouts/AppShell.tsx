import { NavLink, Outlet, useLocation } from "react-router-dom";

const NAV: { to: string; label: string; end?: boolean }[] = [
  { to: "/", label: "工作台", end: true },
  { to: "/chat", label: "会话" },
  { to: "/roles", label: "角色" },
  { to: "/memory", label: "记忆" },
  { to: "/research", label: "研究" },
  { to: "/plugins", label: "插件" },
  { to: "/jobs", label: "任务" },
  { to: "/settings", label: "设置" },
];

export function AppShell() {
  const location = useLocation();
  const isChat = location.pathname.startsWith("/chat");

  return (
    <div className="flex h-full min-h-0 bg-base text-ink">
      <aside className="flex w-[var(--sidebar-width)] shrink-0 flex-col border-r border-line bg-panel">
        <div className="flex h-[var(--topbar-height)] items-center gap-2 border-b border-line px-4">
          <span className="inline-block h-2 w-2 rounded-sm bg-accent" aria-hidden />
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
        {!isChat ? (
          <header className="flex h-[var(--topbar-height)] items-center justify-between border-b border-line bg-panel px-5">
            <div className="flex items-center gap-3 text-[12px] text-muted">
              <span className="uppercase tracking-[0.05em]">数据新鲜度</span>
              <FreshDot label="行情" tone="muted" />
              <FreshDot label="资讯" tone="muted" />
              <FreshDot label="公告" tone="muted" />
              <FreshDot label="基本面" tone="muted" />
            </div>
            <span className="font-num text-[12px] text-muted">M5</span>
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
}: {
  label: string;
  tone: "fresh" | "stale" | "down-source" | "muted";
}) {
  const color =
    tone === "fresh"
      ? "bg-fresh"
      : tone === "stale"
        ? "bg-stale"
        : tone === "down-source"
          ? "bg-down-source"
          : "bg-muted";
  return (
    <span className="inline-flex items-center gap-1.5">
      <span className={`h-1.5 w-1.5 rounded-full ${color}`} aria-hidden />
      {label}
    </span>
  );
}
