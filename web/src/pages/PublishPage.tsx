/**
 * Standalone daily stock commentary publish page.
 */
import { DailyCommentaryPanel } from "./research/DailyCommentaryPanel";

export function PublishPage() {
  return (
    <div className="w-full space-y-6">
      <div>
        <h1 className="text-page font-semibold text-ink">股评发布</h1>
        <p className="mt-1 text-[13px] text-muted">
          每日 AI 股评生成、校验、排版与公众号发布；可仅存草稿或自动发表。
        </p>
      </div>
      <DailyCommentaryPanel />
    </div>
  );
}
