import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import App from "./App";
import type { DemoResponse } from "./api";

const EXAMPLES = ["What is the capital of France?", "Why is the sky blue?"];

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });

function reply(overrides: Partial<DemoResponse> = {}): DemoResponse {
  return {
    source: "live",
    answer: "Paris.",
    notice: null,
    reason: null,
    examples: [],
    provider: "groq",
    model: "openai/gpt-oss-20b",
    cache: "miss",
    latency_ms: 320,
    prompt_tokens: 20,
    completion_tokens: 3,
    cost_usd: 0.000002,
    failed_over_from: null,
    outage: false,
    ip_limit: 10,
    ip_remaining: 9,
    ...overrides,
  };
}

/** Fake backend: `chat` decides each /demo/chat answer; the rest answer like a healthy server. */
function backend(chat: (body: { prompt: string; session_id: string }) => Response | Promise<Response>) {
  const mock = vi.fn(async (url: string, init?: RequestInit) => {
    if (url === "/health") return json({ status: "ok" });
    if (url === "/demo/examples") return json({ examples: EXAMPLES });
    if (url === "/demo/outage") {
      const { enabled } = JSON.parse(init!.body as string);
      return json({ enabled, expires_in_s: enabled ? 300 : null, notice: null });
    }
    if (url === "/demo/chat") return chat(JSON.parse(init!.body as string));
    throw new Error(`unexpected ${url}`);
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

const renderApp = () => render(<App healthRetryMs={5} wakingAfterMs={0} />);

beforeEach(() => localStorage.clear());
afterEach(() => vi.unstubAllGlobals());

describe("Playground", () => {
  it("shows the answer with provider, cache, latency, tokens and cost", async () => {
    backend(() => json(reply()));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: EXAMPLES[0] }));
    expect(await screen.findByText("Paris.")).toBeInTheDocument();
    expect(screen.getByText("groq")).toBeInTheDocument();
    expect(screen.getByText("miss")).toBeInTheDocument();
    expect(screen.getByText("320 ms")).toBeInTheDocument();
    expect(screen.getByText("20 in · 3 out")).toBeInTheDocument();
    expect(screen.getByText("$0.000002")).toBeInTheDocument();
    expect(screen.getByText("9 of 10 live requests left today")).toBeInTheDocument();
  });

  it("walks through a cache hit by sending the same question again", async () => {
    let calls = 0;
    backend(() => json(reply({ cache: calls++ === 0 ? "miss" : "hit", cost_usd: calls === 1 ? 0.01 : 0 })));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: EXAMPLES[0] }));
    await user.click(await screen.findByRole("button", { name: "Send the same question again" }));
    expect(await screen.findByText("hit")).toBeInTheDocument();
    expect(screen.getByText(/Send the same question again and watch the cache/).closest("li")).toHaveClass("done");
  });

  it("switches the outage on for this session and shows the failover", async () => {
    const mock = backend(({ session_id }) =>
      json(reply({ provider: "gemini", failed_over_from: "groq", outage: true, session_id } as never)),
    );
    const user = userEvent.setup();
    renderApp();
    const toggle = await screen.findByRole("switch", { name: "Simulate provider outage" });
    await user.click(toggle);
    await waitFor(() => expect(toggle).toHaveAttribute("aria-checked", "true"));

    await user.click(screen.getByRole("button", { name: EXAMPLES[1] }));
    expect(await screen.findByText("failed over from groq")).toBeInTheDocument();
    expect(screen.getByText("gemini")).toBeInTheDocument();

    const outageCall = mock.mock.calls.find(([u]) => u === "/demo/outage")!;
    const chatCall = mock.mock.calls.find(([u]) => u === "/demo/chat")!;
    const sessionId = JSON.parse(outageCall[1]!.body as string).session_id;
    expect(JSON.parse(chatCall[1]!.body as string).session_id).toBe(sessionId); // same visitor
    expect(sessionId).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
    expect(screen.getByText(/Turn on the outage, then ask something new/).closest("li")).toHaveClass("done");
  });

  it("explains that a cache hit hides the outage", async () => {
    backend(() => json(reply({ cache: "hit", outage: true })));
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("switch", { name: "Simulate provider outage" }));
    await user.click(screen.getByRole("button", { name: EXAMPLES[0] }));
    expect(await screen.findByText(/the outage had no effect/)).toBeInTheDocument();
  });

  it("shows 'waking up the server' while the backend is asleep, then clears it", async () => {
    const awake = backend(() => json(reply()));
    let healthChecks = 0;
    vi.stubGlobal("fetch", async (url: string, init?: RequestInit) => {
      if (url === "/health" && ++healthChecks <= 2) throw new TypeError("server is asleep");
      return awake(url, init);
    });
    renderApp();
    expect(await screen.findByText(/Waking up the server/)).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: EXAMPLES[0] })).toBeInTheDocument();
    expect(screen.queryByText(/Waking up the server/)).not.toBeInTheDocument();
  });

  it("offers the saved prompts when a limit leaves no answer", async () => {
    backend(() =>
      json(
        reply({
          source: "none",
          answer: null,
          notice: "You've used all 10 of your free live requests for today.",
          reason: "ip",
          examples: EXAMPLES,
          provider: null,
          model: null,
          cache: null,
          latency_ms: null,
          ip_remaining: 0,
        }),
      ),
    );
    const user = userEvent.setup();
    renderApp();
    await user.type(await screen.findByLabelText("Your prompt"), "something else");
    await user.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText(/free live requests for today/)).toBeInTheDocument();
    expect(screen.getByText("No saved answer for that prompt. These have one:")).toBeInTheDocument();
    expect(screen.getByText("0 of 10 live requests left today")).toBeInTheDocument();
  });

  it("shows a friendly message when the request can't reach the server", async () => {
    backend(() => {
      throw new TypeError("Failed to fetch");
    });
    const user = userEvent.setup();
    renderApp();
    await user.click(await screen.findByRole("button", { name: EXAMPLES[0] }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Couldn't reach the server/);
  });
});
