import { useMemo } from "react";
import { getTokens } from "../styles/tokens";

type SparkPoint = { t: string; c: number };

type SparklineProps = {
  points: SparkPoint[];
  prevClose: number | null;
  width?: number;
  height?: number;
};

export function Sparkline({
  points,
  prevClose,
  width = 96,
  height = 30,
}: SparklineProps) {
  const tokens = getTokens();

  const geometry = useMemo(() => {
    if (!points || points.length < 2) return null;

    const closes = points.map((p) => p.c);
    let yMin = Math.min(...closes);
    let yMax = Math.max(...closes);
    if (prevClose != null) {
      yMin = Math.min(yMin, prevClose);
      yMax = Math.max(yMax, prevClose);
    }
    if (yMin === yMax) {
      yMin -= 0.01;
      yMax += 0.01;
    }

    const pad = 2;
    const innerW = width - pad * 2;
    const innerH = height - pad * 2;
    const xAt = (i: number) => pad + (i / (points.length - 1)) * innerW;
    const yAt = (v: number) => pad + innerH - ((v - yMin) / (yMax - yMin)) * innerH;

    const linePath = points
      .map((p, i) => `${i === 0 ? "M" : "L"} ${xAt(i).toFixed(2)} ${yAt(p.c).toFixed(2)}`)
      .join(" ");
    const bottom = (pad + innerH).toFixed(2);
    const areaPath = `${linePath} L ${xAt(points.length - 1).toFixed(2)} ${bottom} L ${xAt(0).toFixed(2)} ${bottom} Z`;

    const last = closes[closes.length - 1]!;
    const lineColor =
      prevClose == null ? tokens.text.muted : last >= prevClose ? tokens.up : tokens.down;

    return {
      linePath,
      areaPath,
      lineColor,
      prevY: prevClose != null ? yAt(prevClose) : null,
      pad,
      innerW,
    };
  }, [points, prevClose, width, height, tokens.text.muted, tokens.up, tokens.down]);

  if (!geometry) {
    return (
      <span
        className="inline-flex h-[30px] w-[96px] items-center justify-center text-[11px] text-muted"
        title="当日分时（5分钟）"
      >
        —
      </span>
    );
  }

  return (
    <span title="当日分时（5分钟）" className="inline-flex">
      <svg
        width={width}
        height={height}
        className="block shrink-0"
        aria-hidden
      >
        <title>当日分时（5分钟）</title>
      {geometry.prevY != null ? (
        <line
          x1={geometry.pad}
          y1={geometry.prevY}
          x2={geometry.pad + geometry.innerW}
          y2={geometry.prevY}
          stroke={tokens.text.muted}
          strokeWidth={1}
          strokeDasharray="2 2"
          opacity={0.55}
        />
      ) : null}
      <path d={geometry.areaPath} fill={geometry.lineColor} fillOpacity={0.15} />
      <path
        d={geometry.linePath}
        fill="none"
        stroke={geometry.lineColor}
        strokeWidth={1.2}
        strokeLinejoin="round"
        strokeLinecap="round"
      />
      </svg>
    </span>
  );
}
