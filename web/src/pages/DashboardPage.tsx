import { Link } from "react-router-dom";

export function DashboardPage() {
  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div>
        <h1 className="text-page font-semibold text-ink">工作台</h1>
        <p className="mt-1 text-muted">
          工程脚手架已就绪。后续里程碑将接入会话流式、记忆与研究验证。
        </p>
      </div>

      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        {[
          { label: "今日简报", value: "—", hint: "待 M5 定时任务" },
          { label: "自选异动", value: "0", hint: "待工作记忆" },
          { label: "待回检卡片", value: "0", hint: "待分析卡片" },
          { label: "运行中任务", value: "0", hint: "待调度器" },
        ].map((card) => (
          <div
            key={card.label}
            className="rounded-[8px] border border-line bg-panel p-4 transition-colors duration-150 hover:border-accent-dim"
          >
            <p className="text-[11px] font-semibold uppercase tracking-[0.05em] text-muted">
              {card.label}
            </p>
            <p className="font-num mt-2 text-right text-[22px] text-ink">
              {card.value}
            </p>
            <p className="mt-2 text-[12px] text-muted">{card.hint}</p>
          </div>
        ))}
      </div>

      <div className="rounded-[8px] border border-line bg-panel p-5">
        <h2 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
          设计 tokens
        </h2>
        <div className="mt-4 flex flex-wrap gap-2">
          {(
            [
              ["base", "bg-base"],
              ["panel", "bg-panel"],
              ["elevated", "bg-elevated"],
              ["accent", "bg-accent"],
              ["up", "bg-up"],
              ["down", "bg-down"],
              ["warn", "bg-warn"],
              ["info", "bg-info"],
            ] as const
          ).map(([name, cls]) => (
            <div key={name} className="flex items-center gap-2 text-[12px] text-muted">
              <span
                className={`h-6 w-6 rounded-[4px] border border-line ${cls}`}
              />
              {name}
            </div>
          ))}
        </div>
        <p className="mt-4 text-[13px] text-muted">
          主按钮示例：
          <Link
            to="/settings"
            className="ml-2 inline-flex rounded-[8px] bg-accent px-3 py-1.5 text-[13px] font-medium text-base transition-opacity duration-150 hover:opacity-90"
          >
            打开设置
          </Link>
          <button
            type="button"
            className="ml-2 inline-flex rounded-[8px] border border-line bg-transparent px-3 py-1.5 text-[13px] text-ink transition-colors duration-150 hover:border-accent-dim"
          >
            次要操作
          </button>
        </p>
      </div>
    </div>
  );
}
