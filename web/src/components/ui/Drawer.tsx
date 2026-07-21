import { useEffect, type ReactNode } from "react";
import { Button } from "./Button";

export function Drawer({
  open,
  title,
  onClose,
  children,
  width = 420,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: ReactNode;
  width?: number;
}) {
  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-40 flex justify-end">
      <button
        type="button"
        aria-label="关闭抽屉"
        className="absolute inset-0 bg-base/70"
        onClick={onClose}
      />
      <aside
        className="relative z-10 flex h-full flex-col border-l border-line bg-panel shadow-xl animate-[drawer-in_180ms_ease-out]"
        style={{ width }}
        role="dialog"
        aria-modal="true"
        aria-label={title}
      >
        <div className="flex h-[var(--topbar-height)] items-center justify-between border-b border-line px-4">
          <h2 className="text-[15px] font-semibold text-ink">{title}</h2>
          <Button variant="ghost" size="sm" onClick={onClose}>
            关闭
          </Button>
        </div>
        <div className="min-h-0 flex-1 overflow-auto p-4">{children}</div>
      </aside>
      <style>{`
        @keyframes drawer-in {
          from { transform: translateX(12px); opacity: 0.6; }
          to { transform: translateX(0); opacity: 1; }
        }
        @media (prefers-reduced-motion: reduce) {
          aside { animation: none !important; }
        }
      `}</style>
    </div>
  );
}
