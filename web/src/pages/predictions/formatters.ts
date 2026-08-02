export function formatRetPct(v: number | null | undefined): string | null {
  if (v == null || Number.isNaN(Number(v))) return null;
  const n = Number(v) * 100;
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

export function isFiniteNum(v: unknown): boolean {
  if (v == null) return false;
  const n = Number(v);
  return Number.isFinite(n);
}

export function formatScore(v: unknown): string {
  if (!isFiniteNum(v)) return "—";
  return Number(v).toFixed(3);
}

export function formatFactorTop3(factors: any[]): string {
  const valid = factors.filter(
    (c) => isFiniteNum(c.contribution ?? c.contrib) && isFiniteNum(c.value ?? c.z),
  );
  if (valid.length === 0) return "—";
  return valid
    .slice(0, 3)
    .map((c) => `${c.name}(${Number(c.contribution ?? c.contrib).toFixed(2)})`)
    .join(" ");
}
