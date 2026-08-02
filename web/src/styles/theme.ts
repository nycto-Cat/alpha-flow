/**
 * Theme presets — 2 dark + 2 light eye-care variants.
 */

export const DARK_THEME_IDS = ["xuan", "dai"] as const;

export const LIGHT_THEME_IDS = ["paper", "celadon"] as const;

export const THEME_IDS = [...DARK_THEME_IDS, ...LIGHT_THEME_IDS] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = "alphaflow.theme";

/** Legacy id → current id (localStorage migration). */
const LEGACY_MAP: Record<string, ThemeId> = {
  gold: "xuan",
  velvet: "xuan",
  ember: "xuan",
  slate: "xuan",
  umber: "xuan",
  ink: "xuan",
  nord: "dai",
  tokyo: "dai",
  evergreen: "dai",
  moss: "dai",
  pine: "dai",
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
  xuan: {
    label: "玄金 Xuan Gold",
    description: "玄色夜幕 · 鎏金强调 · 漆器描金",
    scheme: "dark",
    swatch: "#C9A254",
    palette: ["#151210", "#1D1915", "#28221B", "#C9A254"],
  },
  dai: {
    label: "黛月 Dai Moon",
    description: "黛蓝夜色 · 月白强调 · 青花意境",
    scheme: "dark",
    swatch: "#A9C3D6",
    palette: ["#11161C", "#171E27", "#202932", "#A9C3D6"],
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
  return "xuan";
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
