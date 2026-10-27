import { useCallback, useEffect, useRef, useState } from "react";
import {
  ApiError,
  MAX_PROMPT_CHARS,
  getExamples,
  sendChat,
  setOutage,
  waitForServer,
  type DemoResponse,
} from "./api";
import OutageToggle from "./components/OutageToggle";
import ResponsePanel from "./components/ResponsePanel";
import Steps, { type Progress } from "./components/Steps";
import { getSessionId } from "./session";

type Server = "checking" | "waking" | "ready" | "down";

interface Props {
  healthRetryMs?: number; // pause between "is the server up yet?" attempts
  wakingAfterMs?: number; // show "waking up" only if the server is slower than this
}

export default function App({ healthRetryMs = 3000, wakingAfterMs = 1500 }: Props) {
  const [sessionId] = useState(getSessionId);
  const [server, setServer] = useState<Server>("checking");
  const [examples, setExamples] = useState<string[]>([]);
  const [prompt, setPrompt] = useState("");
  const [loading, setLoading] = useState(false);
  const [result, setResult] = useState<DemoResponse | null>(null);
  const [lastPrompt, setLastPrompt] = useState(""); // what `result` answered, for "send it again"
  const [error, setError] = useState<string | null>(null);
  const [outageOn, setOutageOn] = useState(false);
  const [outageBusy, setOutageBusy] = useState(false);
  const [progress, setProgress] = useState<Progress>({ asked: false, sawHit: false, sawFailover: false });
  const outageTimer = useRef<ReturnType<typeof setTimeout>>();

  // Wait for the backend (it may be asleep), then load the example prompts.
  useEffect(() => {
    let cancelled = false;
    const wakingTimer = setTimeout(() => {
      if (!cancelled) setServer((s) => (s === "checking" ? "waking" : s));
    }, wakingAfterMs);
    (async () => {
      const up = await waitForServer({ retryMs: healthRetryMs });
      if (cancelled) return;
      clearTimeout(wakingTimer);
      setServer(up ? "ready" : "down");
      if (!up) return;
      try {
        const list = await getExamples();
        if (!cancelled) setExamples(list);
      } catch {
        /* the playground still works without example chips */
      }
    })();
    return () => {
      cancelled = true;
      clearTimeout(wakingTimer);
    };
  }, [healthRetryMs, wakingAfterMs]);

  useEffect(() => () => clearTimeout(outageTimer.current), []);

  const ask = useCallback(
    async (text: string) => {
      const trimmed = text.trim();
      if (!trimmed || loading) return;
      setLoading(true);
      setError(null);
      try {
        const res = await sendChat(trimmed, sessionId);
        setResult(res);
        setLastPrompt(trimmed);
        if (!res.outage) {
          // the server's outage flag expired (or was never set): keep the toggle honest
          clearTimeout(outageTimer.current);
          setOutageOn(false);
        }
        setProgress((p) => ({
          asked: p.asked || res.source !== "none",
          sawHit: p.sawHit || res.cache === "hit",
          sawFailover: p.sawFailover || (res.outage && res.failed_over_from !== null),
        }));
      } catch (e) {
        setError(
          e instanceof ApiError && e.status === 0
            ? "Couldn't reach the server. Check your connection and try again."
            : e instanceof Error
              ? e.message
              : "Something went wrong.",
        );
      } finally {
        setLoading(false);
      }
    },
    [loading, sessionId],
  );

  const toggleOutage = async () => {
    setOutageBusy(true);
    setError(null);
    try {
      const res = await setOutage(sessionId, !outageOn);
      setOutageOn(res.enabled);
      clearTimeout(outageTimer.current);
      if (res.enabled && res.expires_in_s) {
        outageTimer.current = setTimeout(() => setOutageOn(false), res.expires_in_s * 1000);
      }
      if (res.notice) setError(res.notice);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't change the outage setting.");
    } finally {
      setOutageBusy(false);
    }
  };

  const pick = (text: string) => {
    setPrompt(text);
    void ask(text);
  };

  return (
    <main>
      <header>
        <h1>LLM Gateway playground</h1>
        <p>
          One OpenAI-compatible endpoint in front of Groq and Gemini, with failover, a circuit
          breaker and a semantic cache. Try it live.
        </p>
      </header>

      {server === "waking" && (
        <p className="banner" role="status">
          Waking up the server… Free hosting puts it to sleep when idle, so the first load can take
          up to a minute.
        </p>
      )}
      {server === "down" && (
        <p className="banner error" role="alert">
          The server isn't responding. Reload the page in a minute, or try again later.
        </p>
      )}

      <Steps progress={progress} />

      <form
        className="panel"
        onSubmit={(e) => {
          e.preventDefault();
          void ask(prompt);
        }}
      >
        <label htmlFor="prompt">Your prompt</label>
        <textarea
          id="prompt"
          value={prompt}
          maxLength={MAX_PROMPT_CHARS}
          rows={3}
          placeholder="Ask anything…"
          onChange={(e) => setPrompt(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) {
              e.preventDefault();
              void ask(prompt);
            }
          }}
        />
        <div className="row">
          <span className="count">
            {prompt.length}/{MAX_PROMPT_CHARS}
          </span>
          <button type="submit" disabled={loading || server === "down" || !prompt.trim()}>
            {loading ? "Thinking…" : "Send"}
          </button>
        </div>
        {examples.length > 0 && (
          <div className="chips" aria-label="Example prompts">
            {examples.map((e) => (
              <button key={e} type="button" className="chip" disabled={loading} onClick={() => pick(e)}>
                {e}
              </button>
            ))}
          </div>
        )}
      </form>

      <OutageToggle on={outageOn} busy={outageBusy || server === "down"} onToggle={toggleOutage} />

      {error && (
        <p className="banner error" role="alert">
          {error}
        </p>
      )}

      {result && (
        <ResponsePanel result={result} onPickExample={pick} onAskAgain={() => void ask(lastPrompt)} />
      )}

      <footer>
        Costs are notional: the providers are used on free tiers, priced here at paid list prices.
      </footer>
    </main>
  );
}
