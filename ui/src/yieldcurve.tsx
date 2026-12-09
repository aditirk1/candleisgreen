import { useEffect, useState } from "react";
import { getJSON } from "./api";
import { PriceChart } from "./chart";
import { Term } from "./guide";
import { num } from "./measures";
import { Tech } from "./stock";

// Shape of /api/yield-curve. Research only.
type Point = { months: number; yield_pct: number };
type Factors = { date: string; level: number; slope: number; curvature: number; rmse?: number };
type Spread = { now: number; days: number; days_inverted_past_year: number } | null;
type Curve = { status: string; reason?: string; date?: string; first?: string; source?: string; lambda_per_month?: number; days_fitted?: number;
  observed?: Point[]; fitted?: Point[]; factors?: { now: Factors; month_ago: Factors | null; year_ago: Factors | null };
  spreads?: { "10y_minus_3m": Spread; "10y_minus_2y": Spread }; history?: Factors[]; note?: string };

const label = (m: number) => (m < 12 ? `${m} month${m === 1 ? "" : "s"}` : `${m / 12} year${m === 12 ? "" : "s"}`);

function CurvePlot({ observed, fitted }: { observed: Point[]; fitted: Point[] }) {
  const W = 640, H = 220, L = 44, B = 28, T = 10, R = 10;
  const ys = [...observed, ...fitted].map((p) => p.yield_pct);
  const lo = Math.floor(Math.min(...ys) * 4) / 4, hi = Math.ceil(Math.max(...ys) * 4) / 4;
  const x = (m: number) => L + (Math.sqrt(m) / Math.sqrt(360)) * (W - L - R);  // square-root scale spreads the short end
  const y = (v: number) => T + (1 - (v - lo) / Math.max(hi - lo, 0.25)) * (H - T - B);
  const ticks = [1, 12, 24, 60, 120, 360];
  const levels = [lo, (lo + hi) / 2, hi];
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="curve-plot" role="img" aria-label="Yield by maturity, recorded points and fitted curve">
      {levels.map((v) => <g key={v}><line x1={L} x2={W - R} y1={y(v)} y2={y(v)} className="grid-line" /><text x={L - 6} y={y(v) + 4} textAnchor="end" className="axis-text">{v.toFixed(2)}</text></g>)}
      {ticks.map((m) => <text key={m} x={x(m)} y={H - 8} textAnchor="middle" className="axis-text">{m < 12 ? `${m}m` : `${m / 12}y`}</text>)}
      <polyline fill="none" className="fit-line" points={fitted.map((p) => `${x(p.months)},${y(p.yield_pct)}`).join(" ")} />
      {observed.map((p) => <circle key={p.months} cx={x(p.months)} cy={y(p.yield_pct)} r={3.5} className="obs-dot"><title>{`${label(p.months)}: ${p.yield_pct.toFixed(2)}%`}</title></circle>)}
    </svg>);
}

export function YieldCurvePanel({ tick }: { tick: number }) {
  const [d, setD] = useState<Curve | null>(null);
  useEffect(() => { getJSON<Curve>("/api/yield-curve").then(setD).catch(() => setD({ status: "NOT AVAILABLE", reason: "The request failed" })); }, [tick]);
  if (!d) return <div className="panel muted">Loading</div>;
  if (d.status !== "OK" || !d.factors || !d.observed || !d.fitted) return <section className="panel" data-testid="yield-curve"><h2>Treasury yield curve</h2><p className="na">NOT AVAILABLE. {d.reason}.</p></section>;
  const f = d.factors;
  const s1 = d.spreads?.["10y_minus_3m"], s2 = d.spreads?.["10y_minus_2y"];
  const rows: [string, string, (x: Factors) => number][] = [
    ["Long-run level", "Where yields settle for long maturities", (x) => x.level],
    ["Long minus short", "Positive when long yields are above short ones", (x) => -x.slope],
    ["Middle bulge", "Positive when 2 to 5 year yields sit above the straight line", (x) => x.curvature]];
  return (
    <div data-testid="yield-curve">
      <section className="panel"><h2>Treasury yield curve on {d.date}</h2>
        <CurvePlot observed={d.observed} fitted={d.fitted} />
        <p className="muted small">Dots are Treasury's par yields. The line is the <Term k="nelson_siegel">three-number curve fit</Term>. Percent a year. Source: {d.source}.</p>
        <table aria-label="Yield spreads"><thead><tr><th><Term k="yield_spread">Spread</Term></th><th className="num">Now (percentage points)</th><th className="num">Days below zero, past year</th></tr></thead>
          <tbody>
            {s1 && <tr><td>10 years minus 3 months</td><td className={`num ${s1.now < 0 ? "loss" : ""}`}>{num(s1.now)}</td><td className="num">{s1.days_inverted_past_year} of {s1.days}</td></tr>}
            {s2 && <tr><td>10 years minus 2 years</td><td className={`num ${s2.now < 0 ? "loss" : ""}`}>{num(s2.now)}</td><td className="num">{s2.days_inverted_past_year} of {s2.days}</td></tr>}
          </tbody></table>
      </section>
      <section className="panel"><h2>Shape of the curve over time</h2>
        <table aria-label="Curve factors"><thead><tr><th>Part of the curve (%)</th><th className="num">Now</th><th className="num">A month ago</th><th className="num">A year ago</th></tr></thead>
          <tbody>{rows.map(([name, hint, get]) => <tr key={name}><td title={hint}>{name}</td><td className="num">{num(get(f.now))}</td>
            <td className="num">{f.month_ago ? num(get(f.month_ago)) : "Not available"}</td><td className="num">{f.year_ago ? num(get(f.year_ago)) : "Not available"}</td></tr>)}</tbody></table>
        {d.history && d.history.length > 1 && <PriceChart bars={d.history.map((h) => ({ date: h.date, close: -h.slope }))} candles={false} height={220} label="Long minus short, percentage points" defaultRange="All" />}
        <p className="muted small">Long minus short from the fit, {d.days_fitted} days from {d.first}. {d.note}.</p>
        <Tech summary="Fit details">
          <p className="muted small">Nelson and Siegel (1987) in the form of Diebold and Li (2006), lambda {d.lambda_per_month} per month. Average fit error today {num(f.now.rmse, 3)} percentage points. The slope number in the model has the opposite sign of the long minus short row.</p>
        </Tech>
      </section>
    </div>);
}
