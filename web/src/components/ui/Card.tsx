import type { HTMLAttributes, ReactNode } from "react";

export function Card({
  className = "",
  children,
  ...props
}: HTMLAttributes<HTMLDivElement> & { children?: ReactNode }) {
  return (
    <div
      className={[
        "rounded-[8px] border border-line bg-panel transition-colors duration-150",
        "hover:border-accent-dim",
        className,
      ].join(" ")}
      {...props}
    >
      {children}
    </div>
  );
}

export function CardHeader({
  title,
  action,
}: {
  title: string;
  action?: ReactNode;
}) {
  return (
    <div className="flex items-center justify-between border-b border-line px-4 py-3">
      <h3 className="text-[13px] font-semibold uppercase tracking-[0.05em] text-muted">
        {title}
      </h3>
      {action}
    </div>
  );
}
