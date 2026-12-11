import { FormEvent, useEffect, useState } from "react";
import { getJSON } from "./api";
import { Term } from "./guide";
import { num, p } from "./measures";
import { Tech } from "./stock";

// Shape of /api/volatility/{symbol}. Research only.
type Row = { estimator: string; label: string; covers: string; days: number; status: string; reason?: string; forecast_annual: number | null;
  qlike_vs_baseline?: number; dm_t?: number | null; p_value?: number | null; mse_ratio?: number | null; average_forecast_annual?: number; realized_annual?: number; verdict?: string };
type Sized = { strategy: string; label: string; status: string; reason?: string; cagr?: number; volatility_annual?: number; sharpe_annual?: number | null;
  max_drawdown?: number; expected_shortfall?: number; average_weight?: number; turnover_annual?: number; cost_annual?: number };
type Study = { symbol: string; status: string; reason?: string; days: number; first?: string; last?: string; synthetic?: boolean; source?: string;
  days_with_valid_range?: number; basis?: string;
  comparison?: { status: string; reason?: string; rows: Row[]; loss: string; test: string };
  targeting?: { status: string; reason?: string; days?: number; rows?: Sized[]; target_annual?: number; max_leverage?: number; note?: string };
  garch_latest?: { alpha: number; beta: number; persistence: number } | null };

const TERM: Record<string, string> = { ewma: "ewma", garch: "garch", har: "har", parkinson: "range_volatility", garman_klass: "range_volatility",
  rogers_satchell: "range_volatility", yang_zhang: "range_volatility" };
const verdictClass = (v?: string) => (v === "Beats the baseline" ? "gain" : v === "Worse than the baseline" ? "loss" : "");

export function VolatilityPanel({ tick }: { tick: number }) {
  const [input, setInput] = useState("SPY");
  const [sym, setSym] = useState("SPY");
  const [d, setD] = useState<Study | null>(null);
  useEffect(() => { setD(null); getJSON<Study>(`/api/volatility/${encodeURIComponent(sym)}`).then(setD)
    .catch(() => setD({ symbol: sym, status: "NOT AVAILABLE", reason: "The request failed", days: 0 })); }, [sym, tick]);
  const submit = (e: FormEvent) => { e.preventDefault(); if (input.trim()) setSym(input.trim().toUpperCase()); };
  const c = d?.comparison;
  const t = d?.targeting;
  return (
    <div data-testid="volatility">
      <section className="panel">
        <form className="page-head" onSubmit={submit}>
          <h2>Volatility forecasts for {sym}</h2>
          <span><input aria-label="Ticker for volatility" className="field" value={input} onChange={(e) => setInput(e.target.value)} /> <button type="submit">Show</button></span>
        </form>
        {!d ? <p className="muted">Loading</p> : d.status !== "OK" ? <p className="na">NOT AVAILABLE. {d.reason}.</p> : (<>
          {d.synthetic && <div className="data-banner" role="note"><strong>DEMO DATA.</strong> Every price for {d.symbol} is invented.</div>}
          <p className="muted small">{d.days} trading days from {d.first} to {d.last}. Each forecast is for the next day and uses data up to its own day only. Research only, nothing here sizes an order.</p>
          {c && c.status !== "OK" ? <p className="na">Forecast comparison: not available. {c.reason}.</p> : c && (
            <table aria-label="Forecast comparison">
              <thead><tr><th>Method</th><th>Covers</th><th className="num">Forecast for tomorrow (% a year)</th><th>Against the plain trailing estimate</th>
                <th className="num">Days scored</th></tr></thead>
              <tbody>{c.rows.map((r) => <tr key={r.estimator}>
                <td>{TERM[r.estimator] ? <Term k={TERM[r.estimator]}>{r.label}</Term> : r.label}</td><td className="muted">{r.covers}</td>
                <td className="num">{p(r.forecast_annual)}</td>
                <td className={verdictClass(r.verdict)}>{r.status === "OK" ? r.verdict : `Not available. ${r.reason}`}</td>
                <td className="num">{r.days}</td></tr>)}</tbody>
            </table>)}
          <p className="muted small">Each method is scored on how close its forecast came to the next day's move, with the <Term k="qlike">forecast error score</Term>. A method replaces the plain trailing estimate only if it beats it on days it never saw.</p>
          <Tech summary="Scores and tests">
            {c && c.status === "OK" && <table><thead><tr><th>Method</th><th className="num">Error score minus baseline</th><th className="num">t-statistic</th><th className="num">p-value</th>
              <th className="num">Squared error ratio</th><th className="num">Average forecast (% a year)</th><th className="num">Realized (% a year)</th></tr></thead>
              <tbody>{c.rows.filter((r) => r.status === "OK").map((r) => <tr key={r.estimator}><td>{r.label}</td><td className="num">{num(r.qlike_vs_baseline, 4)}</td>
                <td className="num">{num(r.dm_t, 2)}</td><td className="num">{num(r.p_value, 3)}</td><td className="num">{num(r.mse_ratio, 3)}</td>
                <td className="num">{p(r.average_forecast_annual)}</td><td className="num">{p(r.realized_annual)}</td></tr>)}</tbody></table>}
            <p className="muted small">{c?.loss}. {c?.test}. Days with a valid daily range: {d.days_with_valid_range}.</p>
            {d.garch_latest && <p className="muted small">Latest GARCH fit: alpha {num(d.garch_latest.alpha, 3)}, beta {num(d.garch_latest.beta, 3)}, persistence {num(d.garch_latest.persistence, 3)}.</p>}
          </Tech>
        </>)}
      </section>
      {d?.status === "OK" && t && (
        <section className="panel" data-testid="vol-targeting"><h2><Term k="vol_targeting">Sizing to a steady swing</Term>, target {p(t.target_annual, 0)}% a year</h2>
          {t.status !== "OK" || !t.rows ? <p className="na">NOT AVAILABLE. {t.reason}.</p> : (<>
            <table aria-label="Volatility targeting study">
              <thead><tr><th>How it is held</th><th className="num">Yearly growth (%)</th><th className="num">Volatility (% a year)</th><th className="num">Return per unit of risk</th>
                <th className="num">Largest fall (%)</th><th className="num">Average bad-day loss (%)</th><th className="num">Average weight</th><th className="num">Trading cost (% a year)</th></tr></thead>
              <tbody>{t.rows.map((r) => r.status !== "OK" ? <tr key={r.strategy}><td>{r.label}</td><td colSpan={7} className="muted">Not available. {r.reason}</td></tr> :
                <tr key={r.strategy}><td>{r.label}</td><td className="num">{p(r.cagr)}</td><td className="num">{p(r.volatility_annual)}</td><td className="num">{num(r.sharpe_annual)}</td>
                  <td className="num">{p(r.max_drawdown)}</td><td className="num">{p(r.expected_shortfall, 2)}</td><td className="num">{num(r.average_weight)}</td><td className="num">{p(r.cost_annual, 2)}</td></tr>)}</tbody>
            </table>
            <p className="muted small">{t.days} days. The weight is set at each close from that day's forecast and capped at {num(t.max_leverage, 1)}. {t.note}.</p>
          </>)}
        </section>)}
    </div>);
}
