/**
 * Four-stage publish pipeline badges: generate → connect → draft → publish.
 */
import { useState } from "react";

export type StageState = "pending" | "running" | "success" | "failed" | "skipped";

export type StageEntry = {
  state: StageState;
  detail?: string;
};

export type PublishStages = {
  generate?: StageEntry;
  connect?: StageEntry;
  draft?: StageEntry;
  publish?: StageEntry;
};

const STAGE_META: { key: keyof PublishStages; label: string }[] = [
  { key: "generate", label: "生成" },
  { key: "connect", label: "连接公众号" },
  { key: "draft", label: "发布草稿" },
  { key: "publish", label: "公开发布" },
];

function stateLabel(state: StageState): string {
  switch (state) {
    case "success":
      return "✓";
    case "failed":
      return "✗";
    case "running":
      return "…";
    case "skipped":
      return "—";
    default:
      return "·";
  }
}

function stateText(state: StageState): string {
  switch (state) {
    case "success":
      return "成功";
    case "failed":
      return "失败";
    case "running":
      return "进行中";
    case "skipped":
      return "未启用";
    default:
      return "未开始";
  }
}

function badgeClass(state: StageState): string {
  switch (state) {
    case "success":
      return "border-fresh/45 bg-fresh/12 text-fresh";
    case "failed":
      return "border-up/45 bg-up/12 text-up";
    case "running":
      return "border-info/45 bg-info/12 text-info animate-pulse";
    case "skipped":
      return "border-line bg-transparent text-muted";
    default:
      return "border-line bg-elevated text-muted";
  }
}

function StageBadge({
  label,
  entry,
}: {
  label: string;
  entry: StageEntry | undefined;
}) {
  const [open, setOpen] = useState(false);
  const state = (entry?.state || "pending") as StageState;
  const detail = (entry?.detail || "").trim();
  const showDetail = state === "failed" && detail.length > 0;

  return (
    <span className="relative inline-flex">
      <button
        type="button"
        className={[
          "inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] leading-none",
          badgeClass(state),
          showDetail ? "cursor-help" : "cursor-default",
        ].join(" ")}
        title={showDetail ? detail : `${label}：${stateText(state)}`}
        onClick={() => {
          if (showDetail) setOpen((v) => !v);
        }}
      >
        <span>{label}</span>
        <span aria-hidden>{stateLabel(state)}</span>
      </button>
      {open && showDetail ? (
        <span className="absolute left-0 top-full z-10 mt-1 max-w-[280px] rounded border border-line bg-panel px-2 py-1 text-[11px] text-ink shadow-sm">
          {detail}
        </span>
      ) : null}
    </span>
  );
}

export function StageBadges({ stages }: { stages: PublishStages | null | undefined }) {
  return (
    <div className="flex flex-wrap items-center gap-1">
      {STAGE_META.map(({ key, label }, idx) => (
        <span key={key} className="inline-flex items-center gap-1">
          {idx > 0 ? <span className="text-[10px] text-muted">→</span> : null}
          <StageBadge label={label} entry={stages?.[key]} />
        </span>
      ))}
    </div>
  );
}
