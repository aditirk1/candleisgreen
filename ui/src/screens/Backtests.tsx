import { useEffect, useState } from "react";
import { getJSON } from "../api";
import { dataLabel, signalName } from "../labels";
import { Tech } from "../stock";
import { Term } from "../guide";
import { Deflated, Factors, FactorTable, NA, num, p, RegimeTable, Report } from "../measures";

type Row = {
  signal_id: string; days: number | null; mean_annual: number | null; se_annual: number | null; sharpe: number | null;
  lower_90_double_cost: number | null; economic_pass: boolean | null; data_labels: string[] | null; record_type: string | null; summary: string;
  performance: Report | NA; deflated_sharpe: Deflated; factors: Factors;
};
type Overfit = { status: string; reason?: string; pbo?: number; splits?: number; variants?: number };
type Data = { trial_count: number; method: string; holdout: string; rows: Row[]; overfitting: Overfit };

const p1 = (v: number | null) => (v === null ? "NOT AVAILABLE" : `${(v * 100).toFixed(1)}`);
const ok = (r: Report | NA): r is Report => r.status === "OK";
const short = (x: { status: string; reason?: string }) => (x.status === "OK" ? "" : (x.reason ?? "Not available").replace(/^NOT AVAILABLE\. /, ""));

export function BacktestsScreen({ tick }: { tick: number }) {
  const [data, setData] = useState<Data | null>(null);
  useEffect(() => { getJSON<Data>("/api/backtests").then(setData); }, [tick]);
  if (!data) return <div className="panel muted">Loading</div>;
  return (
    <section className="page">
      <div className="page-head"><h1>Backtests</h1></div>
      <p className="muted">How each signal would have done in the past after trading costs. {data.trial_count} versions tested in total, which matters because testing many versions makes a lucky result more likely.</p>
      {data.rows.length === 0 ? <p className="na">Not available yet. No backtest has been recorded.</p> : (<>
        <div className="panel flush"><table><thead><tr><th>Signal</th><th>Data</th><th className="num">Days tested</th><th className="num">Return after costs (% a year)</th>
          <th className="num"><Term k="sharpe">Return per unit of risk</Term></th>
          <th className="num">Pessimistic case at double costs (% a year)</th><th>Worth trading after costs</th></tr></thead>
          <tbody>{data.rows.map((r) => (
            <tr key={r.signal_id}><td><strong>{signalName(r.signal_id)}</strong></td>
              <td>{(r.data_labels ?? []).map(dataLabel).join(", ") || "Not available"}</td><td className="num">{r.days ?? "Not available"}</td>
              <td className="num">{p1(r.mean_annual)}</td><td className="num">{r.sharpe === null ? "Not available" : r.sharpe.toFixed(2)}</td>
              <td className="num">{p1(r.lower_90_double_cost)}</td>
              <td>{r.economic_pass === null ? "Not available" : r.economic_pass ? "✓ Yes" : "No"}</td></tr>))}
          </tbody></table></div>

        <h2>Risk and luck checks</h2>
        <div className="panel flush"><table data-testid="risk-luck"><thead><tr><th>Signal</th>
          <th className="num"><Term k="cagr">Yearly growth rate</Term> (%)</th>
          <th className="num"><Term k="max_drawdown">Largest fall</Term> (%)</th>
          <th className="num"><Term k="expected_shortfall">Average bad-day loss</Term> (%)</th>
          <th className="num"><Term k="deflated_sharpe">Chance it beats luck</Term></th>
          <th className="num"><Term k="factor_alpha">Return left after known styles</Term> (% a year)</th></tr></thead>
          <tbody>{data.rows.map((r) => {
            const perf = r.performance; const d = r.deflated_sharpe; const f = r.factors;
            return (
              <tr key={r.signal_id}><td><strong>{signalName(r.signal_id)}</strong></td>
                <td className="num">{ok(perf) ? p(perf.cagr) : "Not available"}</td>
                <td className="num">{ok(perf) ? p(perf.max_drawdown) : "Not available"}</td>
                <td className="num">{ok(perf) ? p(perf.tail?.expected_shortfall, 2) : "Not available"}</td>
                <td className="num" title={short(d)}>{d.status === "OK" ? num(d.deflated_sharpe) : "Not available"}</td>
                <td className="num" title={short(f)}>{f.status === "OK" ? `${p(f.alpha_annual)} (t ${num(f.alpha_t, 1)})` : "Not available"}</td></tr>);
          })}</tbody></table></div>
        <p className="muted small">Chance it beats luck counts all {data.trial_count} tested versions. 0.95 or more is the usual bar. {data.rows[0] && short(data.rows[0].deflated_sharpe) ? `Not available: ${short(data.rows[0].deflated_sharpe)}.` : ""}</p>
        <p className="muted small"><Term k="pbo">Chance the best version was luck</Term>: {data.overfitting.status === "OK" ? `${num(data.overfitting.pbo)} across ${data.overfitting.splits} splits of ${data.overfitting.variants} versions` : `not available. ${short(data.overfitting)}`}.</p>
      </>)}
      <p className="muted small">Every result here is a back-test, so it can look better than real trading. Holdout period: {data.holdout.replace(/^NOT AVAILABLE\. /, "not available. ")}.</p>
      <Tech><p>{data.method}.</p>{data.rows.map((r) => (
        <div key={r.signal_id}><p>{r.signal_id}: {r.summary}</p>
          {ok(r.performance) && <RegimeTable r={r.performance.regimes} />}
          <FactorTable f={r.factors} /></div>))}</Tech>
    </section>
  );
}
