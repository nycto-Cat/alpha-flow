/** Research / backtest date-window helpers (localStorage + presets). */

const LS_KEY = "alphaflow.backtest.window";

export type DatePresetId = "1y" | "2y" | "3y" | "ytd" | "custom";

export type StoredWindow = {
  start: string;
  end: string;
  preset: DatePresetId;
};

export function loadStoredWindow(): StoredWindow | null {
  try {
    const raw = localStorage.getItem(LS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredWindow;
    if (parsed?.start && parsed?.end) return parsed;
  } catch {
    /* ignore */
  }
  return null;
}

export function saveStoredWindow(w: StoredWindow): void {
  try {
    localStorage.setItem(LS_KEY, JSON.stringify(w));
  } catch {
    /* ignore */
  }
}

function iso(d: Date): string {
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, "0");
  const day = String(d.getDate()).padStart(2, "0");
  return `${y}-${m}-${day}`;
}

/** Client-side preset (calendar days); server snaps to trading calendar on submit. */
export function presetRange(id: DatePresetId, today = new Date()): { start: string; end: string } {
  const end = new Date(today.getFullYear(), today.getMonth(), today.getDate());
  switch (id) {
    case "1y": {
      const s = new Date(end);
      s.setFullYear(s.getFullYear() - 1);
      return { start: iso(s), end: iso(end) };
    }
    case "2y": {
      const s = new Date(end);
      s.setFullYear(s.getFullYear() - 2);
      return { start: iso(s), end: iso(end) };
    }
    case "3y": {
      const s = new Date(end);
      s.setFullYear(s.getFullYear() - 3);
      return { start: iso(s), end: iso(end) };
    }
    case "ytd":
      return { start: `${end.getFullYear()}-01-01`, end: iso(end) };
    case "custom":
      return { start: iso(end), end: iso(end) };
    default: {
      const _exhaustive: never = id;
      return _exhaustive;
    }
  }
}

export async function fetchDefaultWindow(): Promise<{ start: string; end: string }> {
  const res = await fetch("/api/research/default-window");
  if (!res.ok) {
    const p = presetRange("2y");
    return p;
  }
  const data = (await res.json()) as { start?: string; end?: string };
  if (data.start && data.end) return { start: data.start, end: data.end };
  return presetRange("2y");
}

export const PRESET_LABELS: { id: DatePresetId; label: string }[] = [
  { id: "1y", label: "近1年" },
  { id: "2y", label: "近2年" },
  { id: "3y", label: "近3年" },
  { id: "ytd", label: "今年以来" },
  { id: "custom", label: "自定义" },
];
