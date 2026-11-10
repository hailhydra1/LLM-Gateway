// Thin client for the gateway's public /demo endpoints (see app/api/demo.py).

const BASE = (import.meta.env.VITE_API_BASE ?? "").replace(/\/$/, "");
const REQUEST_TIMEOUT_MS = 60_000;

export const MAX_PROMPT_CHARS = 500;

export type DegradedReason = "ip" | "global" | "providers_down" | "unavailable";

export interface DemoResponse {
  source: "live" | "example" | "none";
  answer: string | null;
  notice: string | null;
  reason: DegradedReason | null;
  examples: string[];
  provider: string | null;
  model: string | null;
  cache: "hit" | "miss" | null;
  latency_ms: number | null;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: number | null;
  failed_over_from: string | null;
  outage: boolean;
  ip_limit: number;
  ip_remaining: number | null;
}

export interface OutageResponse {
  enabled: boolean;
  expires_in_s: number | null;
  notice: string | null;
}

/** The server answered with an error (e.g. 400), or could not be reached at all (status 0). */
export class ApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit, timeoutMs = REQUEST_TIMEOUT_MS): Promise<T> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  let res: Response;
  try {
    res = await fetch(BASE + path, { ...init, signal: controller.signal });
  } catch {
    throw new ApiError("Couldn't reach the server.", 0);
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    let message = `The server answered with an error (${res.status}).`;
    try {
      message = (await res.json()).error.message ?? message; // OpenAI-style error envelope
    } catch {
      /* keep the generic message */
    }
    throw new ApiError(message, res.status);
  }
  return (await res.json()) as T;
}

const postJson = (body: unknown): RequestInit => ({
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(body),
});

export async function getExamples(): Promise<string[]> {
  return (await request<{ examples: string[] }>("/demo/examples")).examples;
}

export function sendChat(prompt: string, sessionId: string): Promise<DemoResponse> {
  return request<DemoResponse>("/demo/chat", postJson({ prompt, session_id: sessionId }));
}

export function setOutage(sessionId: string, enabled: boolean): Promise<OutageResponse> {
  return request<OutageResponse>("/demo/outage", postJson({ session_id: sessionId, enabled }));
}

export interface WaitOptions {
  retryMs?: number;
  maxAttempts?: number;
  onAttemptFailed?: () => void;
}

/**
 * Poll /health until the server answers. Free hosting puts an idle backend to sleep, and the
 * first request after that can take a minute, so a failed attempt means "still waking up".
 * Resolves true once the server is up, false if it never came up.
 */
export async function waitForServer({
  retryMs = 3000,
  maxAttempts = 30,
  onAttemptFailed,
}: WaitOptions = {}): Promise<boolean> {
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      await request("/health", undefined, 8000);
      return true;
    } catch {
      onAttemptFailed?.();
      if (attempt < maxAttempts) await new Promise((r) => setTimeout(r, retryMs));
    }
  }
  return false;
}

export type StatsRange = "24h" | "7d";

export interface StatsBucket {
  start: string; // ISO time, UTC start of the hour (or day)
  requests: number;
  live: number;
  cached: number;
  degraded: number;
  cache_hits: number;
  cache_misses: number;
  fallbacks: number;
  simulated_fallbacks: number;
  tokens: number;
  cost_usd: number;
}

export interface ProviderStats {
  provider: string;
  requests: number;
  tokens: number;
  cost_usd: number;
}

export interface Stats {
  range: StatsRange;
  bucket: "hour" | "day";
  buckets: StatsBucket[];
  providers: ProviderStats[];
  totals: {
    requests: number;
    live: number;
    cached: number;
    degraded: number;
    cache_hit_rate: number | null;
    fallbacks: number;
    simulated_fallbacks: number;
    tokens: number;
    cost_usd: number;
  };
  notional: boolean;
}

export function getStats(range: StatsRange): Promise<Stats> {
  return request<Stats>(`/demo/stats?range=${range}`, undefined, 15_000);
}
