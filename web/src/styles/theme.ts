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
    label: "暗金 Alpha Gold",
    description: "暖调深色 · 默认金融终端",
    scheme: "dark",
    swatch: "#C9A86A",
    palette: ["#121110", "#1A1815", "#232019", "#C9A86A"],
  },
  velvet: {
    label: "绛紫 Velvet",
    description: "深紫罗兰 · 薰衣草强调",
    scheme: "dark",
    swatch: "#A98FD4",
    palette: ["#171521", "#1E1B2A", "#272335", "#A98FD4"],
  },
  evergreen: {
    label: "墨绿 Evergreen",
    description: "森林深色 · 低饱和绿强调",
    scheme: "dark",
    swatch: "#7FA88B",
    palette: ["#101512", "#171E1A", "#1F2823", "#7FA88B"],
  },
  ember: {
    label: "暖炉 Ember",
    description: "暖炉深色 · 珊瑚橙强调",
    scheme: "dark",
    swatch: "#D97757",
    palette: ["#1B1512", "#241C17", "#2E251E", "#D97757"],
  },
  nord: {
    label: "极光 Nord",
    description: "北极夜色 · 冰青强调",
    scheme: "dark",
    swatch: "#88C0D0",
    palette: ["#242933", "#2E3440", "#3B4252", "#88C0D0"],
  },
  tokyo: {
    label: "东京夜 Tokyo Night",
    description: "中性深灰蓝 · 蓝紫强调（无渐变底）",
    scheme: "dark",
    swatch: "#7AA2F7",
    palette: ["#16161E", "#1A1B26", "#24283B", "#7AA2F7"],
  },
  daybreak: {
    label: "暖阳米白 Daybreak",
    description: "暖米浅色 · 琥珀强调",
    scheme: "light",
    swatch: "#A67C2E",
    palette: ["#F7F4EE", "#FFFFFF", "#F0EBE1", "#A67C2E"],
  },
  mist: {
    label: "青瓷 Mist",
    description: "青灰浅色 · 松绿强调",
    scheme: "light",
    swatch: "#3E7A5E",
    palette: ["#F3F6F4", "#FFFFFF", "#E9EFEB", "#3E7A5E"],
  },
  glacier: {
    label: "冷白 Glacier",
    description: "冷灰浅色 · 钢蓝强调",
    scheme: "light",
    swatch: "#4A6FA5",
    palette: ["#F5F7FA", "#FFFFFF", "#EBEFF4", "#4A6FA5"],
  },
  peach: {
    label: "蜜桃 Peach",
    description: "暖粉浅色 · 陶土强调",
    scheme: "light",
    swatch: "#C26E4A",
    palette: ["#FAF3EF", "#FFFFFF", "#F3E8E0", "#C26E4A"],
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
