/**
 * Global data timestamp formatting (plan §8.1 / data provenance).
 * Display form: 「截至 MM-DD HH:mm」
 */

export function formatDataAsOf(
  value: string | Date | null | undefined,
  empty = "截至 —",
): string {
  if (value == null || value === "") return empty;
  const d = typeof value === "string" ? new Date(value) : value;
  if (Number.isNaN(d.getTime())) {
    // Fallback: try slice of ISO-like strings
    const s = String(value);
    const m = s.match(/(\d{4})-(\d{2})-(\d{2})[T\s](\d{2}):(\d{2})/);
    if (m) return `截至 ${m[2]}-${m[3]} ${m[4]}:${m[5]}`;
    return empty;
  }
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const dd = String(d.getDate()).padStart(2, "0");
  const hh = String(d.getHours()).padStart(2, "0");
  const mi = String(d.getMinutes()).padStart(2, "0");
  return `截至 ${mm}-${dd} ${hh}:${mi}`;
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
