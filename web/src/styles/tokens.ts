/**
 * AlphaFlow design tokens (plan §8.1) — JS/TS consumers (ECharts, etc.)
 * Values are read from CSS variables so they follow html[data-theme].
 */

import { useEffect, useState } from "react";
import { getStoredTheme, type ThemeId } from "./theme";

export type DesignTokens = {
  bg: { base: string; panel: string; elevated: string };
  border: { line: string };
  text: { primary: string; muted: string };
  accent: string;
  accentDim: string;
  up: string;
  down: string;
  warn: string;
  info: string;
  fresh: string;
  stale: string;
  downSource: string;
};

const FALLBACK: DesignTokens = {
  bg: { base: "#121110", panel: "#1A1815", elevated: "#232019" },
  border: { line: "#2E2A23" },
  text: { primary: "#EDE8DF", muted: "#8A8378" },
  accent: "#C9A86A",
  accentDim: "#6B5B3E",
  up: "#C2453A",
  down: "#3E7A5E",
  warn: "#C98A2D",
  info: "#5E7A8A",
  fresh: "#3E7A5E",
  stale: "#C98A2D",
  downSource: "#C2453A",
};

function cssVar(name: string, fallback: string): string {
  if (typeof document === "undefined") return fallback;
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || fallback;
}

/** Read current theme CSS variables (call after paint / theme switch). */
export function getTokens(): DesignTokens {
  return {
    bg: {
      base: cssVar("--color-base", FALLBACK.bg.base),
      panel: cssVar("--color-panel", FALLBACK.bg.panel),
      elevated: cssVar("--color-elevated", FALLBACK.bg.elevated),
    },
    border: {
      line: cssVar("--color-line", FALLBACK.border.line),
    },
    text: {
      primary: cssVar("--color-ink", FALLBACK.text.primary),
      muted: cssVar("--color-muted", FALLBACK.text.muted),
    },
    accent: cssVar("--color-accent", FALLBACK.accent),
    accentDim: cssVar("--color-accent-dim", FALLBACK.accentDim),
    up: cssVar("--color-up", FALLBACK.up),
    down: cssVar("--color-down", FALLBACK.down),
    warn: cssVar("--color-warn", FALLBACK.warn),
    info: cssVar("--color-info", FALLBACK.info),
    fresh: cssVar("--color-fresh", FALLBACK.fresh),
    stale: cssVar("--color-stale", FALLBACK.stale),
    downSource: cssVar("--color-down-source", FALLBACK.downSource),
  };
}

/** Live-updating tokens for React (re-reads on theme change). */
export function useThemeTokens(): { tokens: DesignTokens; themeId: ThemeId } {
  const [themeId, setThemeId] = useState<ThemeId>(() =>
    typeof document !== "undefined" ? getStoredTheme() : "gold",
  );
  const [tokens, setTokens] = useState<DesignTokens>(getTokens);

  useEffect(() => {
    const sync = () => {
      const id =
        (document.documentElement.getAttribute("data-theme") as ThemeId) || getStoredTheme();
      setThemeId(id);
      setTokens(getTokens());
    };
    sync();
    window.addEventListener("alphaflow:theme", sync);
    const obs = new MutationObserver(sync);
    obs.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-theme"],
    });
    return () => {
      window.removeEventListener("alphaflow:theme", sync);
      obs.disconnect();
    };
  }, []);

  return { tokens, themeId };
}

/** ECharts base option aligned with current tokens */
export function getChartTheme(t: DesignTokens = getTokens()) {
  return {
    backgroundColor: "transparent",
    textStyle: { color: t.text.primary, fontFamily: "IBM Plex Mono, monospace" },
    legend: { textStyle: { color: t.text.muted } },
    tooltip: {
      backgroundColor: t.bg.elevated,
      borderColor: t.border.line,
      textStyle: { color: t.text.primary },
    },
    grid: { borderColor: t.border.line },
    categoryAxis: {
      axisLine: { lineStyle: { color: t.border.line } },
      axisTick: { lineStyle: { color: t.border.line } },
      axisLabel: { color: t.text.muted },
      splitLine: { show: false },
    },
    valueAxis: {
      axisLine: { lineStyle: { color: t.border.line } },
      axisTick: { lineStyle: { color: t.border.line } },
      axisLabel: { color: t.text.muted },
      splitLine: { lineStyle: { color: t.border.line, opacity: 0.55 } },
    },
    color: [t.accent, t.info, t.up, t.down, t.warn],
  };
}

/** @deprecated Prefer getTokens() / useThemeTokens() for theme-aware colors */
export const tokens: DesignTokens = FALLBACK;

/** @deprecated Prefer getChartTheme() */
export const chartTheme = getChartTheme(FALLBACK);

/** Accent with alpha for area fills */
export function accentAlpha(t: DesignTokens, alpha: number): string {
  const hex = t.accent.replace("#", "");
  if (hex.length !== 6) return t.accent;
  const r = parseInt(hex.slice(0, 2), 16);
  const g = parseInt(hex.slice(2, 4), 16);
  const b = parseInt(hex.slice(4, 6), 16);
  return `rgba(${r},${g},${b},${alpha})`;
}
