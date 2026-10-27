// The demo has no accounts: a random id kept in the browser tells the server whose simulated
// outage is whose. It must match ^[A-Za-z0-9_-]{8,64}$ (see SessionId in app/api/demo.py).

const KEY = "llm-gateway-demo-session";
let inMemory: string | null = null;

function newId(): string {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) return crypto.randomUUID();
  return Array.from({ length: 4 }, () => Math.random().toString(36).slice(2, 10)).join("-");
}

export function getSessionId(): string {
  try {
    const saved = localStorage.getItem(KEY);
    if (saved) return saved;
    const id = newId();
    localStorage.setItem(KEY, id);
    return id;
  } catch {
    // storage blocked (private window, etc.): the id lasts until the page is closed
    return (inMemory ??= newId());
  }
}
