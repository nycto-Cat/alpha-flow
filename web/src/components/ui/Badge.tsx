import type { ReactNode } from "react";

type Tone =
  | "accent"
  | "muted"
  | "up"
  | "down"
  | "warn"
  | "info"
  | "fresh"
  | "stale"
  | "neutral";

const toneClass: Record<Tone, string> = {
  accent: "bg-accent/15 text-accent border-accent-dim/50",
  muted: "bg-elevated text-ink/80 border-line",
  up: "bg-up/15 text-up border-up/30",
  down: "bg-down/15 text-down border-down/30",
  warn: "bg-warn/15 text-warn border-warn/35",
  info: "bg-info/15 text-info border-info/35",
  fresh: "bg-fresh/15 text-fresh border-fresh/35",
  stale: "bg-stale/15 text-stale border-stale/35",
  neutral: "bg-panel text-ink border-line",
};

export function Badge({
  tone = "muted",
  children,
  title,
}: {
  tone?: Tone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span
      title={title}
      className={[
        "inline-flex items-center rounded-[4px] border px-1.5 py-0.5 text-[11px] leading-none",
        toneClass[tone],
      ].join(" ")}
    >
      {children}
    </span>
  );
}
