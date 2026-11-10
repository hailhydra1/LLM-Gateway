import type { Stats, StatsBucket } from "./api";
import { bucketLabel, spendRows, toRows } from "./dashboardData";

const bucket = (over: Partial<StatsBucket>): StatsBucket => ({
  start: "2026-11-11T10:00:00Z",
  requests: 0,
  live: 0,
  cached: 0,
  degraded: 0,
  cache_hits: 0,
  cache_misses: 0,
  fallbacks: 0,
  simulated_fallbacks: 0,
  tokens: 0,
  cost_usd: 0,
  ...over,
});

const stats = (buckets: StatsBucket[], providers: Stats["providers"] = []) =>
  ({ range: "24h", bucket: "hour", buckets, providers, totals: {}, notional: true }) as unknown as Stats;

describe("toRows", () => {
  it("turns hits and misses into a rounded percentage, or null when nothing was looked up", () => {
    const rows = toRows(
      stats([
        bucket({ cache_hits: 1, cache_misses: 2 }),
        bucket({ cache_hits: 0, cache_misses: 0, requests: 3 }),
        bucket({ cache_hits: 3, cache_misses: 0 }),
      ]),
    );
    expect(rows.map((r) => r.hitRate)).toEqual([33, null, 100]);
  });

  it("carries the counts through under the names the charts use", () => {
    const [row] = toRows(
      stats([bucket({ live: 2, cached: 1, degraded: 3, fallbacks: 4, simulated_fallbacks: 5, cost_usd: 0.5 })]),
    );
    expect(row).toMatchObject({ live: 2, cached: 1, degraded: 3, fallbacks: 4, simulated: 5, cost: 0.5 });
  });
});

describe("spendRows", () => {
  it("leaves out the cache and lists the biggest spender first", () => {
    const rows = spendRows(
      stats([], [
        { provider: "cache", requests: 9, tokens: 0, cost_usd: 0 },
        { provider: "groq", requests: 5, tokens: 10, cost_usd: 0.001 },
        { provider: "gemini", requests: 2, tokens: 10, cost_usd: 0.004 },
      ]),
    );
    expect(rows.map((r) => r.provider)).toEqual(["gemini", "groq"]);
  });
});

describe("bucketLabel", () => {
  it("shows a daily bucket as its UTC date, whatever the viewer's time zone", () => {
    const { label } = bucketLabel("2026-11-11T00:00:00Z", "day");
    expect(label).toMatch(/Nov/); // word order depends on the locale
    expect(label).toMatch(/11/);
    expect(bucketLabel("2026-11-11T00:00:00Z", "day").title).toContain("UTC day");
  });
});
