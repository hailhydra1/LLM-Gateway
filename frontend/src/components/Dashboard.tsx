import { useEffect, useState, type ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  LabelList,
  Legend,
  Line,
  LineChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { ApiError, getStats, type Stats, type StatsRange } from "../api";
import { spendRows, toRows, type Row } from "../dashboardData";
import { formatCost, formatPercent } from "../format";

interface Props {
  active?: boolean; // only fetch while the tab is showing
  refreshMs?: number;
  retryMs?: number;
}

// Colours come from CSS variables (styles.css) so light and dark each get their own validated steps.
const axisTick = { fill: "var(--muted)", fontSize: 12 };
const tooltipProps = {
  contentStyle: {
    background: "var(--surface)",
    border: "1px solid var(--border)",
    borderRadius: 8,
    color: "var(--text)",
  },
  labelStyle: { color: "var(--text)", fontWeight: 600 },
  itemStyle: { color: "var(--text)" },
};
// Legend text stays in the text colour (Recharts would otherwise tint it with the series colour).
const legendProps = {
  wrapperStyle: { fontSize: 13 },
  formatter: (value: string) => <span style={{ color: "var(--text)" }}>{value}</span>,
};
// No grow-in animation: the page refreshes every 30 s and would replay it each time.
const still = { isAnimationActive: false };
const barCursor = { fill: "var(--grid)", opacity: 0.6 };
const gap = { stroke: "var(--surface)", strokeWidth: 2 }; // 2px surface gap between stacked fills

const tooltipTitle = (_: unknown, payload: readonly { payload?: Row }[]) =>
  payload?.[0]?.payload?.title ?? "";

function Tile({ label, value, sub }: { label: string; value: string; sub?: string }) {
  return (
    <div className="tile">
      <dt>{label}</dt>
      <dd>{value}</dd>
      {sub && <p>{sub}</p>}
    </div>
  );
}

function Card({ title, note, children }: { title: string; note?: string; children: ReactNode }) {
  return (
    <section className="panel chart">
      <h2>{title}</h2>
      {note && <p className="note">{note}</p>}
      {children}
    </section>
  );
}

// A function returning an element, not a component: Recharts finds axes by their element type, so
// wrapping XAxis in a component of our own would make the chart silently ignore it.
const timeAxis = (rows: Row[]) => (
  <XAxis
    dataKey="label"
    tick={axisTick}
    tickLine={false}
    axisLine={{ stroke: "var(--axis)" }}
    interval={rows.length > 12 ? "preserveStartEnd" : 0}
    minTickGap={20}
  />
);

const countAxis = <YAxis allowDecimals={false} tick={axisTick} tickLine={false} axisLine={false} width={32} />;
const grid = <CartesianGrid stroke="var(--grid)" vertical={false} />;

function Charts({ stats, rows }: { stats: Stats; rows: Row[] }) {
  const spend = spendRows(stats);
  return (
    <div className="charts">
      <Card title="Requests over time" note="Who answered each demo request.">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            {grid}
            {timeAxis(rows)}
            {countAxis}
            <Tooltip {...tooltipProps} labelFormatter={tooltipTitle} cursor={barCursor} />
            <Legend {...legendProps} />
            <Bar {...still} dataKey="live" name="A provider" stackId="r" fill="var(--series-1)" {...gap} />
            <Bar {...still} dataKey="cached" name="The cache" stackId="r" fill="var(--series-2)" {...gap} />
            <Bar
{...still}               dataKey="degraded"
              name="Saved example"
              stackId="r"
              fill="var(--series-3)"
              radius={[4, 4, 0, 0]}
              {...gap}
            />
          </BarChart>
        </ResponsiveContainer>
      </Card>

      <Card
        title="Cache hit rate"
        note="Share of cache lookups that found a similar earlier answer. A gap means no lookups in that period."
      >
        <ResponsiveContainer width="100%" height={240}>
          <LineChart data={rows} margin={{ top: 8, right: 12, left: 0, bottom: 0 }}>
            {grid}
            {timeAxis(rows)}
            <YAxis
              domain={[0, 100]}
              ticks={[0, 50, 100]}
              tickFormatter={(v: number) => `${v}%`}
              tick={axisTick}
              tickLine={false}
              axisLine={false}
              width={40}
            />
            <Tooltip
              {...tooltipProps}
              labelFormatter={tooltipTitle}
              formatter={(v: number) => [`${v}%`, "Cache hit rate"]}
            />
            <Line
              type="linear"
              dataKey="hitRate"
              name="Cache hit rate"
              stroke="var(--series-1)"
              strokeWidth={2}
              dot={{ r: 4, fill: "var(--series-1)", ...gap }}
              activeDot={{ r: 5, fill: "var(--series-1)", ...gap }}
              connectNulls={false}
              isAnimationActive={false}
            />
          </LineChart>
        </ResponsiveContainer>
      </Card>

      <Card title="Failovers" note="Times a backup provider answered because an earlier one failed.">
        <ResponsiveContainer width="100%" height={240}>
          <BarChart data={rows} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
            {grid}
            {timeAxis(rows)}
            {countAxis}
            <Tooltip {...tooltipProps} labelFormatter={tooltipTitle} cursor={barCursor} />
            <Legend {...legendProps} />
            <Bar {...still} dataKey="fallbacks" name="Real provider failure" stackId="f" fill="var(--series-1)" {...gap} />
            <Bar
{...still}               dataKey="simulated"
              name="Visitor's simulated outage"
              stackId="f"
              fill="var(--series-2)"
              radius={[4, 4, 0, 0]}
              {...gap}
            />
          </BarChart>
        </ResponsiveContainer>
      </Card>

      <Card
        title="Notional spend by provider"
        note="Paid list prices; the free tiers cost nothing. Cache hits cost $0 and are not listed."
      >
        {spend.length === 0 ? (
          <p className="note">No provider has answered in this window.</p>
        ) : (
          <ResponsiveContainer width="100%" height={Math.max(100, 56 * spend.length + 16)}>
            <BarChart data={spend} layout="vertical" margin={{ top: 4, right: 80, left: 0, bottom: 0 }}>
              <XAxis type="number" hide domain={[0, "dataMax"]} />
              <YAxis
                type="category"
                dataKey="provider"
                tick={{ fill: "var(--text)", fontSize: 13 }}
                tickLine={false}
                axisLine={{ stroke: "var(--axis)" }}
                width={70}
              />
              <Tooltip
                {...tooltipProps}
                cursor={barCursor}
                formatter={(v: number) => [formatCost(v), "Notional spend"]}
              />
              <Bar {...still} dataKey="cost" name="Notional spend" fill="var(--series-1)" radius={[0, 4, 4, 0]} barSize={22}>
                <LabelList
                  dataKey="cost"
                  position="right"
                  formatter={(v: number) => formatCost(v)}
                  fill="var(--text)"
                  fontSize={12}
                />
              </Bar>
            </BarChart>
          </ResponsiveContainer>
        )}
      </Card>
    </div>
  );
}

/** The same numbers as the charts, for screen readers and anyone who wants exact values. */
function DataTable({ stats, rows }: { stats: Stats; rows: Row[] }) {
  const unit = stats.bucket === "hour" ? "Hour" : "Day";
  const shown = rows.filter((r) => r.requests > 0);
  return (
    <details className="panel table-view">
      <summary>View the data as a table</summary>
      <h3>By {stats.bucket}</h3>
      {shown.length === 0 ? (
        <p className="note">Nothing to list.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>{unit}</th>
                <th>Requests</th>
                <th>Provider</th>
                <th>Cache</th>
                <th>Saved</th>
                <th>Hit rate</th>
                <th>Failovers</th>
                <th>Simulated</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {shown.map((r) => (
                <tr key={r.title}>
                  <th scope="row">{r.title}</th>
                  <td>{r.requests}</td>
                  <td>{r.live}</td>
                  <td>{r.cached}</td>
                  <td>{r.degraded}</td>
                  <td>{r.hitRate === null ? "—" : `${r.hitRate}%`}</td>
                  <td>{r.fallbacks}</td>
                  <td>{r.simulated}</td>
                  <td>{formatCost(r.cost)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3>By provider</h3>
      {stats.providers.length === 0 ? (
        <p className="note">Nothing to list.</p>
      ) : (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Provider</th>
                <th>Requests</th>
                <th>Tokens</th>
                <th>Cost</th>
              </tr>
            </thead>
            <tbody>
              {stats.providers.map((p) => (
                <tr key={p.provider}>
                  <th scope="row">{p.provider}</th>
                  <td>{p.requests}</td>
                  <td>{p.tokens}</td>
                  <td>{formatCost(p.cost_usd)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </details>
  );
}

export default function Dashboard({ active = true, refreshMs = 30_000, retryMs = 5_000 }: Props) {
  const [range, setRange] = useState<StatsRange>("24h");
  const [stats, setStats] = useState<Stats | null>(null);
  const [error, setError] = useState<string | null>(null);

  // Load now, then keep refreshing while the tab is showing. A failure (e.g. the free-tier server is
  // asleep) retries sooner instead of leaving the page stuck.
  useEffect(() => {
    if (!active) return;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout>;
    const load = async () => {
      try {
        const next = await getStats(range);
        if (cancelled) return;
        setStats(next);
        setError(null);
        timer = setTimeout(load, refreshMs);
      } catch (e) {
        if (cancelled) return;
        setError(
          e instanceof ApiError && e.status === 0
            ? "Couldn't reach the server. It may be waking up from sleep, so this retries automatically."
            : `${e instanceof Error ? e.message : "Something went wrong."} Retrying…`,
        );
        timer = setTimeout(load, retryMs);
      }
    };
    void load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [active, range, refreshMs, retryMs]);

  const ready = stats !== null && stats.range === range;
  const rows = ready ? toRows(stats) : [];

  return (
    <div className="dashboard">
      <header className="dash-head">
        <div>
          <h1>Dashboard</h1>
          <p>Live numbers from the public playground. Counts only: no prompts are stored.</p>
        </div>
        <div className="seg" role="group" aria-label="Time range">
          {(["24h", "7d"] as const).map((r) => (
            <button key={r} type="button" aria-pressed={range === r} onClick={() => setRange(r)}>
              {r === "24h" ? "Last 24 hours" : "Last 7 days"}
            </button>
          ))}
        </div>
      </header>

      {error && (
        <p className="banner error" role="alert">
          {error}
        </p>
      )}
      {!ready && !error && (
        <p className="banner" role="status">
          Loading…
        </p>
      )}

      {ready && (
        <>
          <dl className="tiles">
            <Tile
              label="Requests"
              value={String(stats.totals.requests)}
              sub={`${stats.totals.cached} answered by the cache`}
            />
            <Tile label="Cache hit rate" value={formatPercent(stats.totals.cache_hit_rate)} sub="of cache lookups" />
            <Tile
              label="Failovers"
              value={String(stats.totals.fallbacks)}
              sub={`+ ${stats.totals.simulated_fallbacks} simulated`}
            />
            <Tile
              label="Notional spend"
              value={formatCost(stats.totals.cost_usd)}
              sub={`${stats.totals.tokens} tokens`}
            />
          </dl>

          {stats.totals.requests === 0 ? (
            <p className="panel note">
              No demo traffic in this window yet. Send a prompt in the Playground and it shows up here
              within a few seconds.
            </p>
          ) : (
            <Charts stats={stats} rows={rows} />
          )}
          <DataTable stats={stats} rows={rows} />
          {stats.bucket === "day" && (
            <p className="note">Days are UTC days. Times in the 24-hour view are your local time.</p>
          )}
        </>
      )}
    </div>
  );
}
