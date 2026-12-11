import { useEffect, useState } from "react";
import { getJSON } from "./api";
import { pct } from "./format";
import { Term } from "./guide";
import { useMode } from "./theme";

// Shapes returned by /api/performance and inside each /api/backtests row. Measurement only.
export type NA = { status: "NOT AVAILABLE"; reason: string };
export type Regime = { regime: string; days: number; mean_annual: number | null; volatility_annual: number | null; total_return: number | null };
export type Report = {
  status: string; reason?: string; days: number; total_return: number;
  cagr?: number; mean_annual?: number; volatility_annual?: number; volatility_drag_annual?: number;
  sharpe_annual?: number | null; sortino_annual?: number | null; ratio_basis?: string;
  max_drawdown?: number; longest_drawdown_periods?: number; current_drawdown?: number; recovered?: boolean;
  max_drawdown_peak?: string; max_drawdown_trough?: string;
  tail?: { level: number; value_at_risk: number; expected_shortfall: number; tail_days: number };
  regimes?: { status: string; reason?: string; rows?: Regime[]; note?: string };
};
export type Capm = { status: string; reason?: string; days?: number; benchmark: string; alpha_annual?: number; alpha_t?: number; beta?: number; beta_se?: number; r2?: number };
export type Factors = { status: string; reason?: string; days?: number; factor_data_through?: string | null; alpha_annual?: number; alpha_t?: number; r2?: number; loadings?: { factor: string; loading: number; t: number }[] };
export type Deflated = { status: string; reason?: string; sharpe_annual?: number; probabilistic_sharpe?: number; deflated_sharpe?: number; expected_max_sharpe_annual?: number; trials?: number; trials_with_sharpe?: number };
export type Performance = { venue: string; decision_days: number; first: string | null; last: string | null; report: Report; capm: Capm; factors: Factors; benchmark: string };

const REGIME: Record<string, string> = { calm: "Calm days", normal: "Normal days", turbulent: "Turbulent days" };
export const num = (v: number | null | undefined, d = 2) => (v === null || v === undefined ? "Not available" : v.toFixed(d));
export const p = (v: number | null | undefined, d = 1) => (v === null || v === undefined ? "Not available" : pct(v, d));
const reason = (x: { reason?: string }) => (x.reason ?? "").replace(/^NOT AVAILABLE\. /, "");

export function RegimeTable({ r }: { r: Report["regimes"] }) {
  if (!r) return null;
  if (r.status !== "OK" || !r.rows) return <p className="muted small">Calm and turbulent days: not available. {reason(r)}.</p>;
  return (
    <table><caption className="muted small">Split by the benchmark's volatility over the month before each day. {r.note}.</caption>
      <thead><tr><th>Market</th><th className="num">Days</th><th className="num">Average return (% a year)</th><th className="num">Volatility (% a year)</th></tr></thead>
      <tbody>{r.rows.map((x) => <tr key={x.regime}><td>{REGIME[x.regime] ?? x.regime}</td><td className="num">{x.days}</td><td className="num">{p(x.mean_annual)}</td><td className="num">{p(x.volatility_annual)}</td></tr>)}</tbody>
    </table>);
}

export function FactorTable({ f }: { f: Factors }) {
  if (f.status !== "OK" || !f.loadings) return <p className="muted small">Factor attribution: not available. {reason(f)}.</p>;
  return (
    <table><caption className="muted small">{f.days} days, factor data from the Kenneth French library up to {f.factor_data_through}. Reporting only, never a trading input.</caption>
      <thead><tr><th>Factor</th><th className="num">Loading</th><th className="num">t-statistic</th></tr></thead>
      <tbody>{f.loadings.map((x) => <tr key={x.factor}><td>{x.factor}</td><td className="num">{num(x.loading)}</td><td className="num">{num(x.t, 1)}</td></tr>)}
        <tr><td><Term k="factor_alpha">Alpha after factors</Term> (% a year)</td><td className="num">{p(f.alpha_annual)}</td><td className="num">{num(f.alpha_t, 1)}</td></tr></tbody>
    </table>);
}

export function RecordStats({ tick }: { tick: number }) {
  const mode = useMode();
  const [d, setD] = useState<Performance | null>(null);
  const [err, setErr] = useState(false);
  useEffect(() => { getJSON<Performance>("/api/performance").then(setD).catch(() => setErr(true)); }, [tick]);
  if (err) return <p className="muted small">Record measures: not available. The request failed.</p>;
  if (!d) return null;
  const r = d.report;
  if (r.status !== "OK") return <p className="muted small" data-testid="record-stats">Record measures: not available yet. {reason(r)}.</p>;
  const c = d.capm;
  return (
    <div data-testid="record-stats">
      <div className="summary compact" aria-label="Record measures">
        <div className="metric"><div className="label"><Term k="cagr">Yearly growth rate</Term> (%)</div><div className="value small-value">{p(r.cagr)}</div></div>
        <div className="metric"><div className="label"><Term k="max_drawdown">Largest fall</Term> (%)</div><div className="value small-value">{p(r.max_drawdown)}</div>
          <div className="label">{r.recovered ? "Recovered" : `Now ${p(r.current_drawdown)}% below the high`}</div></div>
        <div className="metric"><div className="label"><Term k="sortino">Return per unit of loss risk</Term></div><div className="value small-value">{num(r.sortino_annual)}</div></div>
        <div className="metric"><div className="label"><Term k="expected_shortfall">Average bad-day loss</Term> (%)</div><div className="value small-value">{p(r.tail?.expected_shortfall, 2)}</div></div>
        <div className="metric"><div className="label"><Term k="beta">Market exposure</Term> to {c.benchmark}</div>
          <div className="value small-value">{c.status === "OK" ? num(c.beta) : "Not available"}</div>
          {c.status !== "OK" && <div className="label">{reason(c)}</div>}</div>
      </div>
      <details open={mode === "advanced"}>
        <summary>More measures</summary>
        <table><tbody>
          <tr><td>Daily returns measured</td><td className="num">{r.days}</td></tr>
          <tr><td>Average return (% a year)</td><td className="num">{p(r.mean_annual)}</td></tr>
          <tr><td>Volatility (% a year)</td><td className="num">{p(r.volatility_annual)}</td></tr>
          <tr><td><Term k="volatility_drag">Loss from swings</Term> (% a year)</td><td className="num">{p(r.volatility_drag_annual, 2)}</td></tr>
          <tr><td><Term k="sharpe">Return per unit of risk</Term></td><td className="num">{num(r.sharpe_annual)}</td></tr>
          <tr><td>Longest time below a previous high (days)</td><td className="num">{r.longest_drawdown_periods}</td></tr>
          <tr><td>Worst one-day loss on 95% of days (%)</td><td className="num">{p(r.tail?.value_at_risk, 2)}</td></tr>
          {c.status === "OK" && <tr><td>Alpha against {c.benchmark} (% a year, t-statistic)</td><td className="num">{p(c.alpha_annual)} ({num(c.alpha_t, 1)})</td></tr>}
        </tbody></table>
        <RegimeTable r={r.regimes} />
        <FactorTable f={d.factors} />
        <p className="muted small">{r.ratio_basis}. A short record says little. These numbers describe what happened and never change an order.</p>
      </details>
    </div>);
}
