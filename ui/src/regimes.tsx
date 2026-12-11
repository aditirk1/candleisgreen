import { FormEvent, useEffect, useState } from "react";
import { getJSON } from "./api";
import { PriceChart } from "./chart";
import { Term } from "./guide";
import { num, p } from "./measures";
import { Tech } from "./stock";

// Shape of /api/regimes/{symbol}. Research only.
type State = { name: string; mean_annual: number; volatility_annual: number; stay_probability: number; share_of_days: number; expected_days: number | null; probability_now: number };
type After = { days: number; mean_annual: number | null; volatility_annual: number | null };
type Study = { symbol: string; status: string; reason?: string; days: number; first?: string; last?: string; synthetic?: boolean;
  states?: State[]; now?: { date: string; state: string; turbulent_probability: number; turbulent_probability_tomorrow: number };
  history?: { date: string; turbulent_probability: number }[];
  out_of_sample?: { days: number; first: string | null; share_turbulent: number | null; switches: number; after_turbulent: After; after_calm: After;
    variance_forecast: { days: number; qlike_vs_baseline: number; dm_t: number; p_value: number; verdict: string } };
  fit?: { refits: number; log_likelihood: number; iterations: number; window_days: number }; note?: string };

export function RegimesPanel({ tick }: { tick: number }) {
  const [input, setInput] = useState("SPY");
  const [sym, setSym] = useState("SPY");
  const [d, setD] = useState<Study | null>(null);
  useEffect(() => { setD(null); getJSON<Study>(`/api/regimes/${encodeURIComponent(sym)}`).then(setD)
    .catch(() => setD({ symbol: sym, status: "NOT AVAILABLE", reason: "The request failed", days: 0 })); }, [sym, tick]);
  const submit = (e: FormEvent) => { e.preventDefault(); if (input.trim()) setSym(input.trim().toUpperCase()); };
  const o = d?.out_of_sample;
  const v = o?.variance_forecast;
  return (
    <div data-testid="regimes">
      <section className="panel">
        <form className="page-head" onSubmit={submit}>
          <h2>Market state for {sym}</h2>
          <span><input aria-label="Ticker for market state" className="field" value={input} onChange={(e) => setInput(e.target.value)} /> <button type="submit">Show</button></span>
        </form>
        {!d ? <p className="muted">Loading</p> : d.status !== "OK" || !d.states || !d.now ? <p className="na">NOT AVAILABLE. {d.reason}.</p> : (<>
          {d.synthetic && <div className="data-banner" role="note"><strong>DEMO DATA.</strong> Every price for {d.symbol} is invented.</div>}
          <div className="summary compact three" aria-label="Market state now">
            <div className="metric"><div className="label"><Term k="hmm_regime">State on {d.now.date}</Term></div><div className="value small-value">{d.now.state}</div></div>
            <div className="metric"><div className="label">Chance of turbulent today (%)</div><div className="value small-value">{p(d.now.turbulent_probability, 0)}</div></div>
            <div className="metric"><div className="label">Chance of turbulent tomorrow (%)</div><div className="value small-value">{p(d.now.turbulent_probability_tomorrow, 0)}</div></div>
          </div>
          <table aria-label="Market states"><thead><tr><th>State</th><th className="num">Average return (% a year)</th><th className="num">Volatility (% a year)</th>
            <th className="num">Typical length (days)</th><th className="num">Chance now (%)</th></tr></thead>
            <tbody>{d.states.map((s) => <tr key={s.name}><td>{s.name}</td><td className="num">{p(s.mean_annual)}</td><td className="num">{p(s.volatility_annual)}</td>
              <td className="num">{s.expected_days === null ? "Longer than the fit window" : num(s.expected_days, 0)}</td><td className="num">{p(s.probability_now, 0)}</td></tr>)}</tbody></table>
          <p className="muted small">From the latest fit on the {d.fit?.window_days} trading days before {d.last}. The model finds the states from returns alone.</p>
        </>)}
      </section>
      {d?.status === "OK" && d.history && o && v && (<>
        <section className="panel"><h2><Term k="filtered_probability">Chance of the turbulent state over time</Term></h2>
          <PriceChart bars={d.history.map((h) => ({ date: h.date, close: h.turbulent_probability * 100 }))} candles={false} height={220} label="Chance of turbulent state, percent" defaultRange="All" />
          <p className="muted small">{d.note}.</p>
        </section>
        <section className="panel" data-testid="regime-checks"><h2>Did the state tell us anything about the next day?</h2>
          <table aria-label="Next day by state"><thead><tr><th>Reading the evening before</th><th className="num">Days</th><th className="num">Next-day average return (% a year)</th><th className="num">Next-day volatility (% a year)</th></tr></thead>
            <tbody>
              <tr><td>Turbulent</td><td className="num">{o.after_turbulent.days}</td><td className="num">{p(o.after_turbulent.mean_annual)}</td><td className="num">{p(o.after_turbulent.volatility_annual)}</td></tr>
              <tr><td>Calm</td><td className="num">{o.after_calm.days}</td><td className="num">{p(o.after_calm.mean_annual)}</td><td className="num">{p(o.after_calm.volatility_annual)}</td></tr>
            </tbody></table>
          <p>Next-day volatility forecast against the plain 21-day trailing estimate: <strong>{v.verdict}</strong>.</p>
          <p className="muted small">{o.days} days from {o.first}, all out of sample. Average returns over a few hundred days are mostly noise. The volatility gap is the steadier result.</p>
          <Tech summary="Test details">
            <p className="muted small">Error score minus baseline {num(v.qlike_vs_baseline, 4)}, t-statistic {num(v.dm_t, 2)}, p-value {num(v.p_value, 3)}, over {v.days} days.
              Share of days read as turbulent {p(o.share_turbulent, 0)}%. Switches between states {o.switches}. Refits {d.fit?.refits}, each starting from the previous fit.</p>
          </Tech>
        </section>
      </>)}
    </div>);
}
