import type { Stats } from "./api";

export interface Row {
  label: string; // axis text
  title: string; // fuller text for tooltips and the table
  requests: number;
  live: number;
  cached: number;
  degraded: number;
  hitRate: number | null; // 0-100, null when no cache lookup happened in that bucket
  fallbacks: number;
  simulated: number;
  cost: number;
}

/** Hourly buckets are shown in the viewer's time zone; daily buckets are UTC days. */
export function bucketLabel(startIso: string, bucket: "hour" | "day"): { label: string; title: string } {
  const d = new Date(startIso);
  if (bucket === "hour") {
    const label = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return { label, title: `${d.toLocaleDateString([], { month: "short", day: "numeric" })}, ${label}` };
  }
  const label = d.toLocaleDateString([], { month: "short", day: "numeric", timeZone: "UTC" });
  return { label, title: `${label} (UTC day)` };
}

export function toRows(stats: Stats): Row[] {
  return stats.buckets.map((b) => {
    const lookups = b.cache_hits + b.cache_misses;
    return {
      ...bucketLabel(b.start, stats.bucket),
      requests: b.requests,
      live: b.live,
      cached: b.cached,
      degraded: b.degraded,
      hitRate: lookups ? Math.round((b.cache_hits / lookups) * 100) : null,
      fallbacks: b.fallbacks,
      simulated: b.simulated_fallbacks,
      cost: b.cost_usd,
    };
  });
}

/** Providers that were actually paid for (a cache hit is listed as "cache" and costs nothing). */
export function spendRows(stats: Stats) {
  return stats.providers
    .filter((p) => p.provider !== "cache")
    .map((p) => ({ provider: p.provider, cost: p.cost_usd, requests: p.requests }))
    .sort((a, b) => b.cost - a.cost);
}
