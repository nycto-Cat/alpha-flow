/**
 * AlphaFlow design tokens (plan §8.1) — JS/TS consumers (ECharts, etc.)
 */
export const tokens = {
  bg: {
    base: "#121110",
    panel: "#1A1815",
    elevated: "#232019",
  },
  border: {
    line: "#2E2A23",
  },
  text: {
    primary: "#EDE8DF",
    muted: "#8A8378",
  },
  accent: "#C9A86A",
  accentDim: "#6B5B3E",
  up: "#C2453A",
  down: "#3E7A5E",
  warn: "#C98A2D",
  info: "#5E7A8A",
  fresh: "#3E7A5E",
  stale: "#C98A2D",
  downSource: "#C2453A",
} as const;

export type DesignTokens = typeof tokens;

/** ECharts base option aligned with tokens */
export const chartTheme = {
  backgroundColor: "transparent",
  textStyle: { color: tokens.text.primary, fontFamily: "IBM Plex Mono, monospace" },
  grid: { borderColor: tokens.border.line },
  categoryAxis: {
    axisLine: { lineStyle: { color: tokens.border.line } },
    axisLabel: { color: tokens.text.muted },
    splitLine: { lineStyle: { color: tokens.border.line } },
  },
  valueAxis: {
    axisLine: { lineStyle: { color: tokens.border.line } },
    axisLabel: { color: tokens.text.muted },
    splitLine: { lineStyle: { color: tokens.border.line } },
  },
  color: [tokens.accent, tokens.info, tokens.up, tokens.down, tokens.warn],
} as const;
