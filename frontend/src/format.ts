export function formatLatency(ms: number | null): string {
  if (ms === null) return "—";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`;
}

/** Notional cost (free-tier traffic, priced at paid list prices). Tiny numbers, so show digits. */
export function formatCost(usd: number | null): string {
  if (usd === null) return "—";
  if (usd === 0) return "$0";
  return usd < 0.01 ? `$${usd.toFixed(6)}` : `$${usd.toFixed(4)}`;
}

export function formatTokens(prompt: number, completion: number): string {
  return `${prompt} in · ${completion} out`;
}

/** A 0-1 ratio as a percentage; null (nothing to divide by yet) shows as a dash. */
export function formatPercent(ratio: number | null): string {
  if (ratio === null) return "—";
  return `${Math.round(ratio * 100)}%`;
}
