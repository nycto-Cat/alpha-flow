/**
 * Theme presets (plan §8.1) — dark financial terminal variants only.
 */

export const THEME_IDS = ["gold", "slate", "moss", "umber"] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = "alphaflow.theme";

export const THEME_PRESETS: Record<
  ThemeId,
  { label: string; description: string; swatch: string }
> = {
  gold: {
    label: "暗金",
    description: "暖调深色 · 默认金融终端",
    swatch: "#c9a86a",
  },
  slate: {
    label: "石墨蓝灰",
    description: "冷调石墨 · 蓝灰强调",
    swatch: "#7a9bb8",
  },
  moss: {
    label: "墨绿",
    description: "森林深色 · 低饱和绿强调",
    swatch: "#7a9e78",
  },
  umber: {
    label: "暖棕",
    description: "棕褐深色 · 琥珀强调",
    swatch: "#c4895a",
  },
};

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return THEME_IDS.includes(value as ThemeId);
}

export function getStoredTheme(): ThemeId {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY);
    if (isThemeId(raw)) return raw;
  } catch {
    /* ignore */
  }
  return "gold";
}

export function applyTheme(theme: ThemeId): void {
  document.documentElement.setAttribute("data-theme", theme);
  try {
    localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(new CustomEvent("alphaflow:theme", { detail: theme }));
}

export function initTheme(): ThemeId {
  const theme = getStoredTheme();
  document.documentElement.setAttribute("data-theme", theme);
  return theme;
}
