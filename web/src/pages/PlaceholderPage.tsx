export function PlaceholderPage({ title }: { title: string }) {
  return (
    <div>
      <h1 className="text-page font-semibold text-ink">{title}</h1>
      <p className="mt-2 max-w-prose text-muted">
        页面骨架已预留，将在对应里程碑按 plan 第 8.2 章实现完整交互。
      </p>
    </div>
  );
}
