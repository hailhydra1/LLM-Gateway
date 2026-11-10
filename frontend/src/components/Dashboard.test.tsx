import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import Dashboard from "./Dashboard";
import type { Stats, StatsBucket } from "../api";

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

const bucket = (over: Partial<StatsBucket> = {}): StatsBucket => ({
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

function stats(over: Partial<Stats> = {}): Stats {
  return {
    range: "24h",
    bucket: "hour",
    buckets: [
      bucket({ start: "2026-11-11T09:00:00Z" }),
      bucket({
        requests: 4,
        live: 2,
        cached: 2,
        cache_hits: 2,
        cache_misses: 2,
        fallbacks: 1,
        simulated_fallbacks: 1,
        tokens: 300,
        cost_usd: 0.00042,
      }),
    ],
    providers: [
      { provider: "gemini", requests: 1, tokens: 200, cost_usd: 0.0004 },
      { provider: "groq", requests: 1, tokens: 100, cost_usd: 0.00002 },
      { provider: "cache", requests: 2, tokens: 0, cost_usd: 0 },
    ],
    totals: {
      requests: 4,
      live: 2,
      cached: 2,
      degraded: 0,
      cache_hit_rate: 0.5,
      fallbacks: 1,
      simulated_fallbacks: 1,
      tokens: 300,
      cost_usd: 0.00042,
    },
    notional: true,
    ...over,
  };
}

const urls = (mock: ReturnType<typeof vi.fn>) => mock.mock.calls.map((c) => c[0] as string);

afterEach(() => vi.unstubAllGlobals());

describe("Dashboard", () => {
  it("shows the headline numbers from the server", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(stats())));
    render(<Dashboard />);
    const label = await screen.findByText("Requests", { selector: "dt" });
    const requests = label.closest(".tile") as HTMLElement;
    expect(within(requests).getByText("4")).toBeInTheDocument();
    expect(within(requests).getByText("2 answered by the cache")).toBeInTheDocument();
    const hitRate = screen.getByText("Cache hit rate", { selector: "dt" }).closest(".tile") as HTMLElement;
    expect(within(hitRate).getByText("50%")).toBeInTheDocument();
    expect(screen.getByText("+ 1 simulated")).toBeInTheDocument();
    const spend = screen.getByText("Notional spend", { selector: "dt" }).closest(".tile") as HTMLElement;
    expect(within(spend).getByText("$0.000420")).toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Notional spend by provider" })).toBeInTheDocument();
  });

  it("offers the same numbers as a table, listing only periods with traffic", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => json(stats())));
    render(<Dashboard />);
    await screen.findByText("View the data as a table");
    const tables = screen.getAllByRole("table", { hidden: true });
    expect(within(tables[0]).getAllByRole("row", { hidden: true })).toHaveLength(2); // header + 1 busy hour
    expect(within(tables[1]).getByRole("rowheader", { name: "cache", hidden: true })).toBeInTheDocument();
  });

  it("says so, and skips the charts, when nothing has happened yet", async () => {
    const empty = stats({
      buckets: [bucket()],
      providers: [],
      totals: { ...stats().totals, requests: 0, cached: 0, live: 0, cache_hit_rate: null, fallbacks: 0, simulated_fallbacks: 0, tokens: 0, cost_usd: 0 },
    });
    vi.stubGlobal("fetch", vi.fn(async () => json(empty)));
    render(<Dashboard />);
    expect(await screen.findByText(/No demo traffic in this window yet/)).toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Failovers" })).not.toBeInTheDocument();
    expect(screen.getByText("—")).toBeInTheDocument(); // no hit rate without lookups
  });

  it("loads the 7-day view when asked, and labels days as UTC", async () => {
    const mock = vi.fn(async (url: string) =>
      json(url.endsWith("7d") ? stats({ range: "7d", bucket: "day" }) : stats()),
    );
    vi.stubGlobal("fetch", mock);
    const user = userEvent.setup();
    render(<Dashboard />);
    await screen.findByText("Requests", { selector: "dt" });
    await user.click(screen.getByRole("button", { name: "Last 7 days" }));
    expect(await screen.findByText(/Days are UTC days/)).toBeInTheDocument();
    expect(urls(mock)).toEqual(["/demo/stats?range=24h", "/demo/stats?range=7d"]);
    expect(screen.getByRole("button", { name: "Last 7 days" })).toHaveAttribute("aria-pressed", "true");
  });

  it("explains an unreachable server and retries until it answers", async () => {
    let calls = 0;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        if (++calls < 3) throw new TypeError("network down");
        return json(stats());
      }),
    );
    render(<Dashboard retryMs={5} />);
    expect(await screen.findByRole("alert")).toHaveTextContent(/waking up/);
    expect(await screen.findByText("2 answered by the cache")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  it("shows the server's message when it answers with an error", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => json({ error: { message: "Stats are unavailable right now." } }, 503)),
    );
    render(<Dashboard retryMs={60_000} />);
    expect(await screen.findByRole("alert")).toHaveTextContent("Stats are unavailable right now. Retrying…");
  });

  it("refreshes on its own while the tab is showing", async () => {
    const mock = vi.fn(async () => json(stats()));
    vi.stubGlobal("fetch", mock);
    render(<Dashboard refreshMs={10} />);
    await waitFor(() => expect(mock.mock.calls.length).toBeGreaterThanOrEqual(3));
  });

  it("makes no request while its tab is hidden", async () => {
    const mock = vi.fn(async () => json(stats()));
    vi.stubGlobal("fetch", mock);
    render(<Dashboard active={false} />);
    await new Promise((r) => setTimeout(r, 30));
    expect(mock).not.toHaveBeenCalled();
  });
});
