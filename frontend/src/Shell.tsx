import { lazy, Suspense, useEffect, useState } from "react";
import App from "./App";

// Recharts is most of the bundle; playground visitors shouldn't download it until they open this tab.
const Dashboard = lazy(() => import("./components/Dashboard"));

type Page = "playground" | "dashboard";

const fromHash = (): Page => (window.location.hash === "#/dashboard" ? "dashboard" : "playground");

/**
 * Two pages, with a hash in the URL so the dashboard is linkable. Both stay mounted, so switching
 * tabs doesn't throw away the playground's answer, progress or outage switch.
 */
export default function Shell() {
  const [page, setPage] = useState<Page>(fromHash);
  const [visited, setVisited] = useState(page === "dashboard"); // no stats request until first opened

  useEffect(() => {
    const onHash = () => setPage(fromHash());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    if (page === "dashboard") setVisited(true);
  }, [page]);

  const link = (target: Page, text: string) => (
    <a
      href={target === "dashboard" ? "#/dashboard" : "#/"}
      aria-current={page === target ? "page" : undefined}
    >
      {text}
    </a>
  );

  return (
    <>
      <nav className="tabs" aria-label="Pages">
        {link("playground", "Playground")}
        {link("dashboard", "Dashboard")}
      </nav>
      <div hidden={page !== "playground"}>
        <App />
      </div>
      <main className="wide" hidden={page !== "dashboard"}>
        {visited && (
          <Suspense
            fallback={
              <p className="banner" role="status">
                Loading…
              </p>
            }
          >
            <Dashboard active={page === "dashboard"} />
          </Suspense>
        )}
      </main>
    </>
  );
}
