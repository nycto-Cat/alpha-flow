import type { ReactNode, TdHTMLAttributes, ThHTMLAttributes } from "react";

export function Table({ children }: { children: ReactNode }) {
  return (
    <div className="w-full overflow-auto">
      <table className="w-full border-collapse text-left text-[13px]">{children}</table>
    </div>
  );
}

export function THead({ children }: { children: ReactNode }) {
  return <thead className="text-muted">{children}</thead>;
}

export function TBody({ children }: { children: ReactNode }) {
  return <tbody>{children}</tbody>;
}

export function TR({
  children,
  className = "",
  onClick,
}: {
  children: ReactNode;
  className?: string;
  onClick?: () => void;
}) {
  return (
    <tr
      className={[
        "h-10 border-b border-line/70 odd:[background-color:var(--table-odd)] even:[background-color:var(--table-even)]",
        onClick ? "cursor-pointer hover:[background-color:var(--table-hover)]" : "",
        className,
      ].join(" ")}
      onClick={onClick}
    >
      {children}
    </tr>
  );
}

export function TH({
  children,
  className = "",
  ...props
}: ThHTMLAttributes<HTMLTableCellElement>) {
  return (
    <th
      className={["px-3 py-2 text-[11px] font-semibold uppercase tracking-[0.05em]", className].join(
        " ",
      )}
      {...props}
    >
      {children}
    </th>
  );
}

export function TD({
  children,
  mono,
  align = "left",
  className = "",
  ...props
}: TdHTMLAttributes<HTMLTableCellElement> & {
  mono?: boolean;
  align?: "left" | "right";
}) {
  return (
    <td
      className={[
        "px-3 py-2 text-ink",
        mono ? "font-num" : "",
        align === "right" ? "text-right" : "text-left",
        className,
      ].join(" ")}
      {...props}
    >
      {children}
    </td>
  );
}
