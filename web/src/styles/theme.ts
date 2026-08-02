/**
 * Theme presets — 2 dark + 2 light eye-care variants.
 */

export const DARK_THEME_IDS = ["ink", "pine"] as const;

export const LIGHT_THEME_IDS = ["paper", "celadon"] as const;

export const THEME_IDS = [...DARK_THEME_IDS, ...LIGHT_THEME_IDS] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = "alphaflow.theme";

/** Legacy id → current id (localStorage migration). */
const LEGACY_MAP: Record<string, ThemeId> = {
  gold: "ink",
  velvet: "ink",
  ember: "ink",
  nord: "pine",
  tokyo: "pine",
  evergreen: "pine",
  moss: "pine",
  slate: "ink",
  umber: "ink",
  daybreak: "paper",
  peach: "paper",
  mist: "celadon",
  glacier: "celadon",
};

export type ThemePreset = {
  label: string;
  description: string;
  scheme: "dark" | "light";
  /** Accent chip */
  swatch: string;
  /** Mini palette: base, panel, elevated, accent */
  palette: [string, string, string, string];
};

export const THEME_PRESETS: Record<ThemeId, ThemePreset> = {
  ink: {
    label: "暖墨 Warm Ink",
    description: "暖灰深色 · 柔沙强调 · 护眼主选",
    scheme: "dark",
    swatch: "#C8B08A",
    palette: ["#1B1917", "#232019", "#2B2823", "#C8B08A"],
  },
  pine: {
    label: "松烟 Pine Smoke",
    description: "松绿深色 · 灰绿强调",
    scheme: "dark",
    swatch: "#93AC9B",
    palette: ["#171C1A", "#1F2623", "#283029", "#93AC9B"],
  },
  paper: {
    label: "暖纸 Warm Paper",
    description: "米白暖纸 · 哑金强调 · 护眼主选",
    scheme: "light",
    swatch: "#A08B5F",
    palette: ["#F4F0E6", "#FBF8F0", "#EAE4D5", "#A08B5F"],
  },
  celadon: {
    label: "青瓷 Celadon",
    description: "青灰浅色 · 黛绿强调",
    scheme: "light",
    swatch: "#6E8F7D",
    palette: ["#F0F3F0", "#F8FAF8", "#E4EAE4", "#6E8F7D"],
  },
};

export function isThemeId(value: string | null | undefined): value is ThemeId {
  return THEME_IDS.includes(value as ThemeId);
}

export function isLightTheme(id: ThemeId): boolean {
  return THEME_PRESETS[id].scheme === "light";
}

export function resolveThemeId(raw: string | null | undefined): ThemeId | null {
  if (!raw) return null;
  if (isThemeId(raw)) return raw;
  const mapped = LEGACY_MAP[raw];
  return mapped ?? null;
}

export function getStoredTheme(): ThemeId {
  try {
    const raw = localStorage.getItem(THEME_STORAGE_KEY);
    const id = resolveThemeId(raw);
    if (id) return id;
  } catch {
    /* ignore */
  }
  return "ink";
}

export function applyTheme(theme: ThemeId): void {
  const root = document.documentElement;
  root.setAttribute("data-theme", theme);
  root.setAttribute("data-scheme", isLightTheme(theme) ? "light" : "dark");
  try {
    localStorage.setItem(THEME_STORAGE_KEY, theme);
  } catch {
    /* ignore */
  }
  window.dispatchEvent(new CustomEvent("alphaflow:theme", { detail: theme }));
}

export function initTheme(): ThemeId {
  const theme = getStoredTheme();
  applyTheme(theme);
  return theme;
}
