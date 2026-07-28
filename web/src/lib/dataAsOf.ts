/**
 * Global data timestamp formatting (plan §8.1 / data provenance).
 * Always render in Asia/Shanghai (北京时间), never browser-local / raw UTC.
 * Display form: 「截至 MM-DD HH:mm」
 */

const CN_TZ = "Asia/Shanghai";

function partsInChina(d: Date): {
  mm: string;
  dd: string;
  hh: string;
  mi: string;
  ss: string;
  yyyy: string;
} {
  const fmt = new Intl.DateTimeFormat("en-CA", {
    timeZone: CN_TZ,
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
  const bag: Record<string, string> = {};
  for (const p of fmt.formatToParts(d)) {
    if (p.type !== "literal") bag[p.type] = p.value;
  }
  // en-CA hour12:false can yield "24" for midnight — normalize
  const hh = bag.hour === "24" ? "00" : bag.hour || "00";
  return {
    yyyy: bag.year || "0000",
    mm: bag.month || "01",
    dd: bag.day || "01",
    hh,
    mi: bag.minute || "00",
    ss: bag.second || "00",
  };
}

export function formatDataAsOf(
  value: string | Date | null | undefined,
  empty = "截至 —",
): string {
  if (value == null || value === "") return empty;
  const d = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(d.getTime())) {
    const s = String(value);
    const m = s.match(/(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})/);
    if (m) return `截至 ${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
    return empty;
  }
  const { mm, dd, hh, mi } = partsInChina(d);
  return `截至 ${mm}-${dd} ${hh}:${mi}`;
}

/** Full China-local clock for snapshot badges: HH:mm:ss */
export function formatCnClock(
  value: string | Date | null | undefined,
  empty = "—",
): string {
  if (value == null || value === "") return empty;
  const d = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(d.getTime())) return empty;
  const { hh, mi, ss } = partsInChina(d);
  return `${hh}:${mi}:${ss}`;
}

/**
 * China-local date+time for EOD / off-session badges.
 * Must include the calendar date — clock-only (15:00:00) is ambiguous when
 * the board snapshot may lag multiple trading days after maintenance.
 */
export function formatCnDateTime(
  value: string | Date | null | undefined,
  empty = "—",
): string {
  if (value == null || value === "") return empty;
  const d = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(d.getTime())) {
    const s = String(value);
    const m = s.match(/(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})(?::(\d{2}))?/);
    if (m) return `${m[1]}-${m[2]}-${m[3]} ${m[4]}:${m[5]}:${m[6] || "00"}`;
    return empty;
  }
  const { yyyy, mm, dd, hh, mi, ss } = partsInChina(d);
  return `${yyyy}-${mm}-${dd} ${hh}:${mi}:${ss}`;
}

/** China-local calendar date: YYYY-MM-DD */
export function formatCnDate(
  value: string | Date | null | undefined,
  empty = "—",
): string {
  if (value == null || value === "") return empty;
  const raw = typeof value === "string" ? value.trim() : value;
  if (typeof raw === "string" && /^\d{4}-\d{2}-\d{2}$/.test(raw)) return raw;
  const d = typeof raw === "string" ? new Date(raw) : raw;
  if (Number.isNaN(d.getTime())) {
    const s = String(raw);
    const m = s.match(/(\d{4})-(\d{2})-(\d{2})/);
    if (m) return `${m[1]}-${m[2]}-${m[3]}`;
    return empty;
  }
  const { yyyy, mm, dd } = partsInChina(d);
  return `${yyyy}-${mm}-${dd}`;
}

/** Today's calendar date in Asia/Shanghai (YYYY-MM-DD). */
export function cnTodayYmd(now = new Date()): string {
  return formatCnDate(now);
}

/** N calendar days before today in Asia/Shanghai. */
export function cnDaysAgoYmd(n: number, now = new Date()): string {
  const { yyyy, mm, dd } = partsInChina(now);
  const base = new Date(Date.UTC(Number(yyyy), Number(mm) - 1, Number(dd)));
  base.setUTCDate(base.getUTCDate() - n);
  return formatCnDate(base);
}

/** Compact China-local datetime for lists: MM-DD HH:mm */
export function formatCnDateTimeShort(
  value: string | Date | null | undefined,
  empty = "—",
): string {
  if (value == null || value === "") return empty;
  const d = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(d.getTime())) {
    const s = String(value);
    const m = s.match(/(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})/);
    if (m) return `${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
    return empty;
  }
  const { mm, dd, hh, mi } = partsInChina(d);
  return `${mm}-${dd} ${hh}:${mi}`;
}

export function isDemoSource(source: string | null | undefined): boolean {
  return Boolean(source && String(source).startsWith("alphaflow.demo."));
}

/** Parse 「[source, asof]」 citation markers from assistant text / evidence lines. */
export function parseCitations(
  text: string,
): Array<{ source: string; data_asof: string }> {
  const out: Array<{ source: string; data_asof: string }> = [];
  const re = /\[([^[\],]+),\s*([^[\]]+)\]/g;
  let m: RegExpExecArray | null;
  while ((m = re.exec(text || ""))) {
    const source = m[1].trim();
    const data_asof = m[2].trim();
    if (!source || !data_asof) continue;
    if (out.some((c) => c.source === source && c.data_asof === data_asof)) continue;
    out.push({ source, data_asof });
  }
  return out;
}
