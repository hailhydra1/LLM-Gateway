export interface Progress {
  asked: boolean;
  sawHit: boolean;
  sawFailover: boolean;
}

const STEPS: { key: keyof Progress; text: string }[] = [
  { key: "asked", text: "Ask anything (pick an example below)" },
  { key: "sawHit", text: "Send the same question again and watch the cache answer it" },
  { key: "sawFailover", text: "Turn on the outage, then ask something new and watch it fail over" },
];

/** The 60-second tour; each step ticks itself off when the response shows it happened. */
export default function Steps({ progress }: { progress: Progress }) {
  return (
    <ol className="steps" aria-label="Try it in 60 seconds">
      {STEPS.map(({ key, text }) => (
        <li key={key} className={progress[key] ? "done" : undefined}>
          <span className="tick" aria-hidden="true">
            {progress[key] ? "✓" : ""}
          </span>
          <span>
            {text}
            {progress[key] && <span className="sr-only"> (done)</span>}
          </span>
        </li>
      ))}
    </ol>
  );
}
