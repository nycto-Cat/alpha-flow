/**
 * Theme presets — 6 dark + 4 light financial terminal variants.
 */

export const DARK_THEME_IDS = [
  "gold",
  "velvet",
  "evergreen",
  "ember",
  "nord",
  "tokyo",
] as const;

export const LIGHT_THEME_IDS = ["daybreak", "mist", "glacier", "peach"] as const;

export const THEME_IDS = [...DARK_THEME_IDS, ...LIGHT_THEME_IDS] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = "alphaflow.theme";

/** Legacy id → current id (localStorage migration). */
const LEGACY_MAP: Record<string, ThemeId> = {
  moss: "evergreen",
  slate: "velvet",
  umber: "ember",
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
  gold: {
    label: "暗金 Espresso Ivory",
    description: "浓缩咖啡黑 · 象牙强调",
    scheme: "dark",
    swatch: "#E1DCC9",
    palette: ["#0B0805", "#1F150C", "#2B1D11", "#E1DCC9"],
  },
  velvet: {
    label: "靛海 Indigo Teal",
    description: "深靛蓝 · 青碧强调",
    scheme: "dark",
    swatch: "#36ADA3",
    palette: ["#121358", "#1A1C66", "#232F72", "#36ADA3"],
  },
  evergreen: {
    label: "苍岭 Moss",
    description: "苔原深绿 · 橄榄绿强调",
    scheme: "dark",
    swatch: "#8BAE66",
    palette: ["#1B211A", "#232B21", "#2C3629", "#8BAE66"],
  },
  ember: {
    label: "赤陶 Ember",
    description: "深陶棕 · 暖橙强调",
    scheme: "dark",
    swatch: "#E77B49",
    palette: ["#1F0D0A", "#2B1410", "#3A1C15", "#E77B49"],
  },
  nord: {
    label: "极光薄荷 Mint Aurora",
    description: "深青黑 · 薄荷强调",
    scheme: "dark",
    swatch: "#B0E4CC",
    palette: ["#091413", "#0F1D1A", "#162723", "#B0E4CC"],
  },
  tokyo: {
    label: "岩夜 Taupe Night",
    description: "深夜蓝 · 灰褐强调",
    scheme: "dark",
    swatch: "#CAAA98",
    palette: ["#202940", "#28304A", "#333B57", "#CAAA98"],
  },
  daybreak: {
    label: "杏光 Apricot",
    description: "暖杏浅色 · 杏橙强调",
    scheme: "light",
    swatch: "#DB8956",
    palette: ["#FBF6EC", "#FFFFFF", "#F6EBD9", "#DB8956"],
  },
  mist: {
    label: "苔径 Sage",
    description: "米灰浅色 · 苔绿强调",
    scheme: "light",
    swatch: "#778873",
    palette: ["#F7F4EC", "#FFFFFF", "#EDE8DB", "#778873"],
  },
  glacier: {
    label: "浅滩 Shoal",
    description: "冰蓝浅色 · 海蓝强调",
    scheme: "light",
    swatch: "#5E8FB8",
    palette: ["#F4F8FA", "#FFFFFF", "#E9F1F5", "#5E8FB8"],
  },
  peach: {
    label: "樱雾 Blossom",
    description: "樱粉浅色 · 雾紫强调",
    scheme: "light",
    swatch: "#A687C9",
    palette: ["#FAF4F0", "#FFFFFF", "#F5E9E6", "#A687C9"],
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
  return "gold";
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
