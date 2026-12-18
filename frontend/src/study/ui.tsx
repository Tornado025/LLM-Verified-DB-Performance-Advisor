import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { useStudy, type Study } from "./data";

export function StudyPage({
  step,
  title,
  lead,
  children,
}: {
  step?: string;
  title: string;
  lead: ReactNode;
  children: (study: Study) => ReactNode;
}) {
  const { data, error } = useStudy();
  return (
    <article className="study">
      <header className="study-head">
        {step && <div className="kicker">{step}</div>}
        <h1>{title}</h1>
        <p className="lead">{lead}</p>
      </header>
      {error && (
        <div className="callout warn">
          Could not load the study data ({error}). Run <code>python backend/scripts/export_study_data.py</code>{" "}
          and reload.
        </div>
      )}
      {!data && !error && <p role="status">Loading results…</p>}
      {data && children(data)}
    </article>
  );
}

export function Card({
  title,
  sub,
  children,
  wide,
}: {
  title?: ReactNode;
  sub?: ReactNode;
  children: ReactNode;
  wide?: boolean;
}) {
  return (
    <section className={`card${wide ? " wide" : ""}`}>
      {(title || sub) && (
        <div className="card-head">
          {title && <h2>{title}</h2>}
          {sub && <p>{sub}</p>}
        </div>
      )}
      {children}
    </section>
  );
}

export function Stats({ items }: { items: [ReactNode, ReactNode, ReactNode?][] }) {
  return (
    <div className="stats">
      {items.map(([value, label, note], i) => (
        <div className="stat" key={i}>
          <div className="stat-value">{value}</div>
          <div className="stat-label">{label}</div>
          {note && <div className="stat-note">{note}</div>}
        </div>
      ))}
    </div>
  );
}

export function Callout({
  tone = "info",
  title,
  children,
}: {
  tone?: "info" | "good" | "warn" | "bad";
  title?: string;
  children: ReactNode;
}) {
  return (
    <div className={`callout ${tone}`}>
      {title && <strong>{title}</strong>}
      <div>{children}</div>
    </div>
  );
}

export function Explain({ items }: { items: [string, ReactNode][] }) {
  return (
    <dl className="explain">
      {items.map(([term, body]) => (
        <div key={term}>
          <dt>{term}</dt>
          <dd>{body}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Steps({ items }: { items: [string, ReactNode][] }) {
  return (
    <ol className="steps">
      {items.map(([title, body], i) => (
        <li key={i}>
          <span className="step-num">{i + 1}</span>
          <div>
            <strong>{title}</strong>
            <p>{body}</p>
          </div>
        </li>
      ))}
    </ol>
  );
}

export function Slider({
  label,
  value,
  min,
  max,
  step = 1,
  onChange,
  format,
  hint,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  onChange: (v: number) => void;
  format?: (v: number) => string;
  hint?: string;
}) {
  return (
    <label className="slider">
      <span className="slider-top">
        <span>{label}</span>
        <output>{format ? format(value) : value}</output>
      </span>
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={value}
        onChange={(e) => onChange(Number(e.target.value))}
      />
      {hint && <small>{hint}</small>}
    </label>
  );
}

export function Segmented<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label?: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <div className="segmented-wrap">
      {label && <span className="seg-label">{label}</span>}
      <div className="segmented" role="radiogroup" aria-label={label}>
        {options.map(([v, text]) => (
          <button
            key={v}
            type="button"
            role="radio"
            aria-checked={v === value}
            className={v === value ? "on" : ""}
            onClick={() => onChange(v)}
          >
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}

export function Select<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: [T, string][];
  onChange: (v: T) => void;
}) {
  return (
    <label className="select">
      <span>{label}</span>
      <select value={value} onChange={(e) => onChange(e.target.value as T)}>
        {options.map(([v, text]) => (
          <option key={v} value={v}>
            {text}
          </option>
        ))}
      </select>
    </label>
  );
}

export function Verdict({ state }: { state: string | null | undefined }) {
  const s = (state ?? "–").toUpperCase();
  const tone =
    s === "PASS" || s === "APPLY_INDEX" || s === "APPLY_REWRITE" || s === "HARMLESS"
      ? "good"
      : s === "FAIL" || s === "HARMFUL"
        ? "bad"
        : s === "BLOCK" || s === "BORDERLINE"
          ? "warn"
          : "neutral";
  return <span className={`verdict ${tone}`}>{s.replace("_", " ").toLowerCase()}</span>;
}

export function Next({ to, label }: { to: string; label: string }) {
  return (
    <div className="next">
      <Link to={to}>Next: {label} →</Link>
    </div>
  );
}

export function Evidence({ children }: { children: ReactNode }) {
  return <p className="evidence">Evidence: {children}</p>;
}

export const CHART = {
  ink: "#1f2937",
  muted: "#6b7280",
  grid: "#e5e7eb",
  accent: "#2563eb",
  accent2: "#93c5fd",
  good: "#15803d",
  bad: "#dc2626",
  warn: "#d97706",
  neutral: "#9ca3af",
};

export function stateColor(state: string | null | undefined): string {
  const s = (state ?? "").toUpperCase();
  if (s === "PASS") return CHART.good;
  if (s === "FAIL") return CHART.bad;
  if (s === "BLOCK" || s === "CONTINUE") return CHART.warn;
  return CHART.neutral;
}
