interface Props {
  on: boolean;
  busy: boolean;
  onToggle: () => void;
}

export default function OutageToggle({ on, busy, onToggle }: Props) {
  return (
    <div className={`outage ${on ? "on" : ""}`}>
      <div>
        <strong>Simulate provider outage</strong>
        <p>
          {on
            ? "The first provider is down for you only. Ask a new question to watch the gateway fail over. It switches itself off after a few minutes."
            : "Pretend the primary provider is down. Only your session is affected."}
        </p>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={on}
        aria-label="Simulate provider outage"
        className="switch"
        disabled={busy}
        onClick={onToggle}
      >
        <span className="knob" />
      </button>
    </div>
  );
}
