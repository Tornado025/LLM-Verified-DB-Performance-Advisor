import { lazy, Suspense, useEffect, useState } from "react";
import { BrowserRouter, Link, NavLink, Route, Routes, useLocation } from "react-router-dom";
import { getHealth } from "./api";
import { useApi } from "./hooks/useApi";
import { usePolling } from "./hooks/usePolling";
import { Badge } from "./components/Badge";
import { ErrorBanner } from "./components/ErrorBanner";
import { ToastProvider } from "./components/Toast";
import "./styles/base.css";
import "./styles/pages.css";
import "./styles/study.css";
import Overview from "./pages/Overview";
import NewRun from "./pages/NewRun";
import Runs from "./pages/Runs";
import RunDetail from "./pages/RunDetail";
import Home from "./study/pages/Home";
const Applied = lazy(() => import("./pages/Applied"));
const Experiments = lazy(() => import("./pages/Experiments"));
const Dataset = lazy(() => import("./study/pages/Dataset"));
const Propose = lazy(() => import("./study/pages/Propose"));
const Filter = lazy(() => import("./study/pages/Filter"));
const Equivalence = lazy(() => import("./study/pages/Equivalence"));
const Race = lazy(() => import("./study/pages/Race"));
const Guard = lazy(() => import("./study/pages/Guard"));
const Decide = lazy(() => import("./study/pages/Decide"));
const Monitor = lazy(() => import("./study/pages/Monitor"));
const GuardAccuracy = lazy(() => import("./study/pages/GuardAccuracy"));
const FlashSales = lazy(() => import("./study/pages/FlashSales"));
const Counters = lazy(() => import("./study/pages/Counters"));

type NavItem = [path: string, label: string, num?: string];
const NAV: [string, NavItem[]][] = [
  [
    "Explained · real results",
    [
      ["/", "The project in one page"],
      ["/dataset", "Data, reports & traffic"],
    ],
  ],
  [
    "The pipeline",
    [
      ["/step/propose", "Observe & propose", "1"],
      ["/step/filter", "Safety & plan filter", "2"],
      ["/step/equivalence", "Equivalence", "3"],
      ["/step/race", "Race", "4"],
      ["/step/guard", "Guard", "5"],
      ["/step/decide", "Decide & confirm", "6"],
      ["/step/monitor", "Approve, apply, watch", "7"],
    ],
  ],
  [
    "Proof",
    [
      ["/proof/guard-accuracy", "Is the guard right?"],
      ["/proof/flash-sales", "Why flash sales matter"],
      ["/proof/counters", "Counting work vs time"],
    ],
  ],
  [
    "Live demo · mock proposals",
    [
      ["/demo", "Reports"],
      ["/new", "New run"],
      ["/runs", "Runs"],
      ["/applied", "Applied changes"],
      ["/experiments", "Result files"],
    ],
  ],
];

function Shell() {
  const health = useApi(getHealth);
  usePolling(async () => {
    health.reload();
  }, 15000);
  const location = useLocation();
  const [open, setOpen] = useState(false);
  useEffect(() => {
    setOpen(false);
    window.scrollTo(0, 0);
  }, [location.pathname]);
  const isDemo = ["/demo", "/new", "/runs", "/applied", "/experiments"].some((p) => location.pathname.startsWith(p));
  return (
    <>
      <header className="topbar">
        <button className="menu-btn" type="button" aria-label="Menu" onClick={() => setOpen((o) => !o)}>
          ☰
        </button>
        <Link className="brand" to="/">
          Verify-before-tune
          <span className="brand-sub">LLM database tuning, checked by measurement</span>
        </Link>
        <div className="health" aria-label="Service health">
          {[
            ["Postgres", health.data?.postgres],
            ["HypoPG", health.data?.hypopg],
            ["Query stats", health.data?.pg_stat_statements],
            ["LLM", health.data?.llm.ok],
          ].map(([label, ok]) => (
            <Badge key={String(label)} state={ok === undefined ? "hold" : ok ? "pass" : "fail"}>
              {String(label)}
            </Badge>
          ))}
        </div>
      </header>
      <div className="workspace">
        <aside className={`sidebar${open ? " open" : ""}`}>
          {NAV.map(([group, items]) => (
            <div key={group} className="nav-group">
              <div className="nav-label">{group}</div>
              <nav aria-label={group}>
                {items.map(([path, label, num]) => (
                  <NavLink key={path} to={path} end={path === "/"}>
                    {num && <span className="nav-num">{num}</span>}
                    {label}
                  </NavLink>
                ))}
              </nav>
            </div>
          ))}
        </aside>
        <main>
          {isDemo && (health.error || health.data?.postgres === false) && (
            <ErrorBanner message="PostgreSQL is not reachable — start it with docker compose up -d db" />
          )}
          {isDemo && (
            <div className="demo-note">
              Live demo: proposals come from a fixed set so runs are repeatable; every measurement after that is real. Full guard
              runs take 25–45 minutes per fix; see <Link to="/step/guard">The guard</Link> for the finished overnight results.
            </div>
          )}
          <Suspense fallback={<p role="status">Loading page…</p>}>
            <Routes>
              <Route path="/" element={<Home />} />
              <Route path="/dataset" element={<Dataset />} />
              <Route path="/step/propose" element={<Propose />} />
              <Route path="/step/filter" element={<Filter />} />
              <Route path="/step/equivalence" element={<Equivalence />} />
              <Route path="/step/race" element={<Race />} />
              <Route path="/step/guard" element={<Guard />} />
              <Route path="/step/decide" element={<Decide />} />
              <Route path="/step/monitor" element={<Monitor />} />
              <Route path="/proof/guard-accuracy" element={<GuardAccuracy />} />
              <Route path="/proof/flash-sales" element={<FlashSales />} />
              <Route path="/proof/counters" element={<Counters />} />
              <Route path="/demo" element={<Overview />} />
              <Route path="/new" element={<NewRun />} />
              <Route path="/runs" element={<Runs />} />
              <Route path="/runs/:jobId" element={<RunDetail />} />
              <Route path="/applied" element={<Applied />} />
              <Route path="/experiments" element={<Experiments />} />
              <Route
                path="*"
                element={
                  <>
                    <h1>Page not found</h1>
                    <Link className="button" to="/">
                      Back to the start
                    </Link>
                  </>
                }
              />
            </Routes>
          </Suspense>
        </main>
      </div>
    </>
  );
}

export function App() {
  return (
    <ToastProvider>
      <Shell />
    </ToastProvider>
  );
}

export default function Root() {
  return (
    <BrowserRouter>
      <App />
    </BrowserRouter>
  );
}
