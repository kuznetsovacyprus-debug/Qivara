"use client";
import { useState } from "react";
import { Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Costs() {
  const { t } = useT();
  const [group, setGroup] = useState("day");
  const { data: budgets, reload } = useApi<any[]>("/api/ai/budgets");
  const { data: costs } = useApi<any[]>(`/api/ai/costs?group_by=${group}&days=30`, [group]);
  const { data: usage } = useApi<any[]>("/api/ai/usage?limit=100");
  const [b, setB] = useState<any>({ scope: "global", scope_value: "", period: "day", currency: "USD", limit_amount: 10, alert_threshold_pct: 80 });
  const [err, setErr] = useState<string | null>(null);
  return (
    <>
      <h1>{t("costs")}</h1>
      <h2>{t("budgets")}</h2>
      <table><thead><tr><th>Scope</th><th>Period</th><th>Spent</th><th>Limit</th><th>%</th><th>Alert at</th><th></th></tr></thead>
        <tbody>{budgets?.map((x) => <tr key={x.id}><td>{x.scope} {x.scope_value}</td><td>{x.period}</td><td>{x.spent.toFixed(4)} {x.currency}</td><td>{x.limit}</td><td>{x.pct?.toFixed(1)}</td><td>{x.alert_threshold_pct}%</td>
          <td><button className="danger" onClick={async () => { await api(`/api/ai/budgets/${x.id}`, { method: "DELETE" }); reload(); }}>×</button></td></tr>)}</tbody></table>
      <div className="panel form-grid">
        <div><label>scope</label><select value={b.scope} onChange={(e) => setB({ ...b, scope: e.target.value })}>{["global", "provider", "model", "novel", "chapter", "locale", "task_type", "purpose"].map((s) => <option key={s}>{s}</option>)}</select></div>
        <div><label>scope_value (novel id / ru / en / task)</label><input value={b.scope_value} onChange={(e) => setB({ ...b, scope_value: e.target.value })} /></div>
        <div><label>period</label><select value={b.period} onChange={(e) => setB({ ...b, period: e.target.value })}>{["day", "month", "total"].map((s) => <option key={s}>{s}</option>)}</select></div>
        <div><label>currency</label><input value={b.currency} onChange={(e) => setB({ ...b, currency: e.target.value })} /></div>
        <div><label>limit_amount</label><input type="number" value={b.limit_amount} onChange={(e) => setB({ ...b, limit_amount: e.target.value })} /></div>
        <div><label>alert_threshold_pct</label><input type="number" value={b.alert_threshold_pct} onChange={(e) => setB({ ...b, alert_threshold_pct: Number(e.target.value) })} /></div>
        <div><button className="primary" onClick={async () => { setErr(null); try { await api("/api/ai/budgets", { body: { ...b, scope_value: b.scope_value || null } }); reload(); } catch (e) { setErr((e as Error).message); } }}>{t("create")}</button></div>
      </div>
      <Err e={err} />
      <h2>Costs (30 days)</h2>
      <div className="row panel"><select value={group} onChange={(e) => setGroup(e.target.value)}>{["day", "provider", "model", "task_type", "locale", "novel"].map((g) => <option key={g}>{g}</option>)}</select>
        <a href="/api/ai/costs.csv?days=30">CSV export</a></div>
      <table><thead><tr><th>{group}</th><th>Cost</th><th>Calls</th><th>Failed</th><th>Tokens in/out</th><th>Avg latency</th></tr></thead>
        <tbody>{costs?.map((c, i) => <tr key={i}><td>{c.key}</td><td>{c.cost.toFixed(4)} {c.currency}</td><td>{c.calls}</td><td>{c.failed}</td><td>{c.input_tokens}/{c.output_tokens}</td><td>{c.avg_latency_ms?.toFixed(0)} ms</td></tr>)}</tbody></table>
      <h2>Recent AI calls</h2>
      <table><tbody>{usage?.map((u) => <tr key={u.id}><td>{fmtDate(u.created_at)}</td><td>{u.status}</td><td>{u.provider}/{u.model}{u.is_mock && " (mock)"}</td><td>{u.task_type}</td><td>{u.locale}</td><td>{u.actual_cost ?? u.estimated_cost} {u.currency}</td><td className="err">{u.error}</td></tr>)}</tbody></table>
    </>
  );
}
