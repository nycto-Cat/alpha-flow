import type { ReactNode } from "react";

type Tone = "warn" | "info" | "up" | "fresh" | "muted";

const toneClass: Record<Tone, string> = {
  warn: "border-warn/45 bg-warn/12 text-warn",
  info: "border-info/45 bg-info/12 text-info",
  up: "border-up/45 bg-up/12 text-up",
  fresh: "border-fresh/45 bg-fresh/12 text-fresh",
  muted: "border-line bg-elevated text-ink/85",
};

export function Banner({
  tone = "warn",
  children,
  action,
}: {
  tone?: Tone;
  children: ReactNode;
  action?: ReactNode;
}) {
  return (
    <div
      className={[
        "flex items-start justify-between gap-3 rounded-[8px] border px-3 py-2 text-[13px]",
        toneClass[tone],
      ].join(" ")}
      role="status"
    >
      <div className="min-w-0 flex-1">{children}</div>
      {action}
    </div>
  );
}
