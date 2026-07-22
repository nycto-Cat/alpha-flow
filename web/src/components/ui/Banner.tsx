import type { ReactNode } from "react";

type Tone = "warn" | "info" | "up" | "fresh" | "muted";

const toneClass: Record<Tone, string> = {
  warn: "border-warn/40 bg-warn/10 text-warn",
  info: "border-info/40 bg-info/10 text-info",
  up: "border-up/40 bg-up/10 text-up",
  fresh: "border-fresh/40 bg-fresh/10 text-fresh",
  muted: "border-line bg-elevated/80 text-muted",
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
