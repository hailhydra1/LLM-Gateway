import type { DemoResponse } from "../api";
import { formatCost, formatLatency, formatTokens } from "../format";

interface Props {
  result: DemoResponse;
  onPickExample: (prompt: string) => void;
  onAskAgain: () => void;
}

function Stat({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="stat">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

export default function ResponsePanel({ result, onPickExample, onAskAgain }: Props) {
  const live = result.source === "live";
  return (
    <section className="panel response" aria-live="polite" aria-label="Response">
      {result.notice && (
        <p className="notice" role="status">
          {result.notice}
        </p>
      )}

      {result.answer ? (
        <p className="answer">{result.answer}</p>
      ) : (
        <div className="empty">
          <p>No saved answer for that prompt. These have one:</p>
          <div className="chips">
            {result.examples.map((e) => (
              <button key={e} type="button" className="chip" onClick={() => onPickExample(e)}>
                {e}
              </button>
            ))}
          </div>
        </div>
      )}

      {live && (
        <>
          <dl className="stats">
            <Stat label="Answered by">
              <span className="badge provider">{result.provider}</span>
              {result.failed_over_from && (
                <span className="badge failover">failed over from {result.failed_over_from}</span>
              )}
            </Stat>
            <Stat label="Cache">
              {result.cache ? (
                <span className={`badge cache-${result.cache}`}>{result.cache}</span>
              ) : (
                "—"
              )}
            </Stat>
            <Stat label="Latency">{formatLatency(result.latency_ms)}</Stat>
            <Stat label="Tokens">{formatTokens(result.prompt_tokens, result.completion_tokens)}</Stat>
            <Stat label="Cost (notional)">{formatCost(result.cost_usd)}</Stat>
            <Stat label="Model">{result.model}</Stat>
          </dl>

          {result.cache === "hit" && result.outage && (
            <p className="hint">
              The cache answered before any provider was asked, so the outage had no effect. Ask
              something new to see the failover.
            </p>
          )}
          {result.cache === "miss" && !result.outage && (
            <p className="hint">
              <button type="button" className="link" onClick={onAskAgain}>
                Send the same question again
              </button>{" "}
              to see a cache hit.
            </p>
          )}
        </>
      )}

      {result.ip_remaining !== null && (
        <p className="quota">
          {result.ip_remaining} of {result.ip_limit} live requests left today
        </p>
      )}
    </section>
  );
}
