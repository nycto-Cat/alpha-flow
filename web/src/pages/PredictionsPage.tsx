import { useState } from "react";
import { Link } from "react-router-dom";
import { Banner } from "../components/ui";
import { PredictionsScoreboard } from "./predictions/PredictionsScoreboard";

export function PredictionsPage() {
  const [error, setError] = useState<string | null>(null);

  return (
    <div className="flex h-full w-full flex-col gap-4">
      <header className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-page font-semibold text-ink">预测战绩</h1>
          <p className="mt-1 max-w-3xl text-[13px] text-muted">
            前向实盘预测战绩——每日真实产生、到期真实结算，终极裁判
          </p>
        </div>
        <Link
          to="/research?tab=replay"
          className="text-[12px] text-accent hover:underline"
        >
          查看历史回放实验 →
        </Link>
      </header>

      {error ? (
        <Banner tone="up">
          <span>{error}</span>
        </Banner>
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto">
        <PredictionsScoreboard onError={setError} />
      </div>
    </div>
  );
}
