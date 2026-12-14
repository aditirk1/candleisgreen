import { useEffect, useState, type ReactElement } from "react";
import { Continuous, Execution, getJSON, OrderRow, post } from "../api";
import { modelName, plainReason } from "../labels";
import { qty, sideLabel, signalText, timeET, usd } from "../format";

function Orders({ rows, actions }: { rows: OrderRow[]; actions?: (r: OrderRow) => ReactElement }) {
  if (rows.length === 0) return <p className="muted">None</p>;
  return (
    <table><thead><tr><th>Ticker</th><th>Side</th><th className="num">Shares</th><th className="num">Signal</th><th>Model</th><th>Status</th><th>Reason</th>{actions && <th>Action</th>}</tr></thead>
      <tbody>{rows.map((r) => (
        <tr key={r.proposal_id}><td>{r.symbol}</td><td>{sideLabel(r.side)}</td><td className="num">{qty(r.quantity)}</td>
          <td className="num">{signalText(r.signal_strength, /^(crypto_trend|fx_trend)\b/.test(r.model) ? "past_return" : "score")}</td>
          <td className="muted">{modelName(r.model)}</td><td>{r.status.replace(/_/g, " ")}</td><td className="muted" title={plainReason(r.reason)}>{plainReason(r.reason.split("\n")[0])}</td>
          {actions && <td>{actions(r)}</td>}</tr>))}
      </tbody></table>
  );
}

const PHASES: Record<string, string> = {
  "pre-market": "Pre-market. Continuous stock trading waits for the regular session",
  regular: "Regular session. Stock strategies are checked every minute",
  "after-hours": "After-hours. Stock strategies wait for the next regular session",
  closed: "Closed. Stock strategies wait for the next session",
};

function ContinuousPanel({ c, actions }: { c: Continuous; actions: (r: OrderRow) => ReactElement }) {
  return (
    <section className="panel"><h2>Continuous trading</h2>
      <p>US market now: {PHASES[c.us_phase] ?? c.us_phase}. Crypto is checked around the clock, currencies Sunday evening to Friday evening.</p>
      <p className="muted">{c.last_tick ? `Last check ${timeET(c.last_tick)}, ${c.tick_status.replace(/_/g, " ")}` : "Not running. Start it with make trade"}. {c.evidence}.</p>
      <table><thead><tr><th>Strategy</th><th>Market</th><th>Rule</th><th>Account</th><th>Source</th></tr></thead>
        <tbody>{c.strategies.map((s) => (
          <tr key={s.model}><td>{modelName(s.model)}{s.enabled ? "" : " (off)"}</td><td>{s.market}</td><td className="muted">{s.rule}</td>
            <td className="muted">{s.account}{s.setup ? <><br /><span className="sev-info">{s.setup}</span></> : null}</td><td className="muted">{s.source}</td></tr>))}
        </tbody></table>
      <h2>Intraday momentum on past data</h2>
      {c.history_test && c.history_test.mean_bps !== undefined ? (
        <p>{c.history_test.start} to {c.history_test.end}: {c.history_test.trades} trades, average {c.history_test.mean_bps.toFixed(1)} bps per trade after
          {" "}{c.history_test.cost_bps_round_trip} bps costs, {((c.history_test.hit_rate ?? 0) * 100).toFixed(0)}% winners,
          t-statistic {c.history_test.t_stat === null || c.history_test.t_stat === undefined ? "NOT AVAILABLE" : c.history_test.t_stat.toFixed(2)}. <span className="muted">{c.history_test.label}.</span></p>
      ) : <p className="muted">Not run yet. Run it with: python -m candleisgreen.intraday backtest --workdir var/live</p>}
      <h2>Waiting for approval</h2>
      <p className="muted">Each proposal expires {c.proposal_ttl_minutes} minutes after it is made. Approving a stock entry also approves its exit the same day.</p>
      <Orders rows={c.approval_queue} actions={actions} />
      <h2>Recent continuous orders</h2><Orders rows={c.orders} />
      {c.log.length > 0 && <><h2>Recent checks</h2>
        <table><thead><tr><th>Time</th><th>Strategy</th><th>Market</th><th>Result</th></tr></thead>
          <tbody>{c.log.map((l, i) => (
            <tr key={i}><td>{timeET(l.at)}</td><td>{modelName(l.model)}</td><td>{l.symbol}</td><td className="muted">{l.event}{l.reason ? `: ${l.reason}` : ""}</td></tr>))}
          </tbody></table></>}
    </section>
  );
}

export function ExecutionScreen({ tick, onChange }: { tick: number; onChange: () => void }) {
  const [data, setData] = useState<Execution | null>(null);
  const [err, setErr] = useState<string | null>(null);
  useEffect(() => { getJSON<Execution>("/api/execution").then(setData).catch((e) => setErr(String(e))); }, [tick]);

  async function act(id: string, verb: "approve" | "reject") {
    const r = await post(`/api/proposals/${id}/${verb}`);
    if (!r.ok) setErr(`${verb} failed (${r.status})`);
    onChange();
  }
  if (err) return <div className="panel loss">{err}</div>;
  if (!data) return <div className="panel muted">Loading</div>;
  const decide = (r: OrderRow) => (
    <span style={{ display: "flex", gap: 6 }}>
      <button onClick={() => act(r.proposal_id, "approve")}>Approve</button>
      <button className="danger" onClick={() => act(r.proposal_id, "reject")}>Reject</button>
    </span>);
  return (
    <>
      {data.continuous && <ContinuousPanel c={data.continuous} actions={decide} />}
      <section className="panel"><h2>{data.venue} approval queue for {data.session_date ?? "NOT AVAILABLE"}</h2>
        <Orders rows={data.approval_queue} actions={decide} />
      </section>
      <section className="panel"><h2>Orders</h2><Orders rows={data.orders} /></section>
      <div className="grid2">
        <section className="panel"><h2>Fills</h2>
          {data.fills.length === 0 ? <p className="muted">None</p> : (
            <table><thead><tr><th>Time</th><th>Ticker</th><th>Side</th><th className="num">Shares</th><th className="num">Price (USD)</th><th className="num">Slippage (bps)</th><th>Venue</th></tr></thead>
              <tbody>{data.fills.map((f) => (
                <tr key={f.fill_id}><td>{timeET(f.filled_at)}</td><td>{f.symbol}</td><td>{sideLabel(f.side)}</td><td className="num">{qty(f.quantity)}</td>
                  <td className="num">{usd(f.price)}</td><td className="num">{f.slippage_bps === null ? "NOT AVAILABLE" : f.slippage_bps.toFixed(2)}</td><td>{f.venue}</td></tr>))}
              </tbody></table>)}
        </section>
        <section className="panel"><h2>Reconciliation</h2>
          <p className={data.reconciliation.status === "MISMATCH" ? "loss" : data.reconciliation.status === "MATCHED" ? "" : "na"}>{data.reconciliation.status}. {data.reconciliation.reason}</p>
          <h2>Slippage by window</h2>
          {data.execution_quality.length === 0 ? <p className="muted">No fills yet</p> : (
            <table><thead><tr><th>Window</th><th className="num">Fills</th><th className="num">Mean (bps)</th><th className="num">95% interval (bps)</th></tr></thead>
              <tbody>{data.execution_quality.map((w) => (
                <tr key={w.window}><td>{w.window}</td><td className="num">{w.fills}</td><td className="num">{w.mean_bps.toFixed(2)}</td>
                  <td className="num">{w.interval_95 ? `${w.interval_95[0].toFixed(2)} to ${w.interval_95[1].toFixed(2)}` : "NOT AVAILABLE"}</td></tr>))}
              </tbody></table>)}
          <p className="muted">{data.execution_quality_note}</p>
          <h2>Kill switch</h2><p>{data.kill_switch === null ? "NOT AVAILABLE. Risk service unreachable" : data.kill_switch ? "ON. New orders are blocked" : "OFF"}</p>
        </section>
      </div>
    </>
  );
}
