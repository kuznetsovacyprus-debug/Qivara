"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const money = (x: any) => (x === null || x === undefined ? "—" : `$${Number(x).toFixed(4)}`);

function Group({ title, rows, k }: { title: string; rows?: any[]; k: string }) {
  if (!rows?.length) return null;
  return (
    <div className="panel" style={{ flex: 1, minWidth: 320 }}>
      <h3>{title}</h3>
      <table><thead><tr><th>{k}</th><th>calls</th><th>confirmed</th><th>estimated</th><th>total</th><th>tokens in / out / reasoning</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r[k]}><td>{r[k]}</td><td>{r.calls}</td><td>{money(r.confirmed)}</td><td>{money(r.estimated)}</td><td><b>{money(r.total)}</b></td>
          <td className="muted">{r.input_tokens} / {r.output_tokens} / {r.reasoning_tokens}</td></tr>)}</tbody></table>
    </div>
  );
}

export default function AIOperations() {
  const { t } = useT();
  const ctl = useApi<any>("/api/ai/control");
  const [days, setDays] = useState(30);
  const bd = useApi<any>(`/api/ai/costs/breakdown?days=${days}`);
  const acc = useApi<any>("/api/ai/costs/accepted-chapters");
  const unk = useApi<any[]>("/api/ai/unknown-calls");
  const circ = useApi<any[]>("/api/ai/circuits");
  const ev = useApi<any[]>("/api/ai/events?limit=200");
  const [reason, setReason] = useState("");
  const [billed, setBilled] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => {
    setErr(null);
    try { await fn(); ctl.reload(); unk.reload(); circ.reload(); ev.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const c = ctl.data;
  return (
    <>
      <h1>{t("ai_ops")}</h1>
      <div className="note">{t("ai_ops_note")}</div>
      <Err e={err} />
      {c && <div className="panel">
        <div className="row">
          <span>{t("ai_pause")}: <Badge v={c.paused ? "paused" : "running"} /></span>
          <button onClick={() => run(async () => { await api("/api/ai/control", { body: { paused: !c.paused, reason } }); })}>{c.paused ? t("ai_resume_btn") : t("ai_pause_btn")}</button>
          <span>{t("ai_kill")}: <Badge v={c.kill_switch ? "on" : "off"} /></span>
          <button className={c.kill_switch ? "" : "danger"} onClick={() => run(async () => { await api("/api/ai/control", { body: { kill_switch: !c.kill_switch, reason } }); })}>{c.kill_switch ? t("ai_kill_off") : t("ai_kill_on")}</button>
          <input placeholder={t("reason")} value={reason} onChange={(e) => setReason(e.target.value)} />
        </div>
        <div className="muted">live calls (server): {String(c.live_calls_enabled)} {c.jobs_held && `· ${t("ai_jobs_held")}`}</div>
      </div>}

      {!!unk.data?.length && <><h2>{t("ai_unknown")}</h2>
        <div className="muted">{t("ai_unknown_note")}</div>
        <table><thead><tr><th>when</th><th>model</th><th>task</th><th>estimate</th><th>error</th><th>billed USD</th><th></th></tr></thead>
          <tbody>{unk.data.map((u) => <tr key={u.id}><td>{fmtDate(u.created_at)}</td><td>{u.provider} / {u.model}</td><td>{u.task_type} {u.locale}</td><td>{money(u.estimated_cost)}</td><td className="muted">{u.error}</td>
            <td><input style={{ width: 90 }} placeholder="estimate" value={billed[u.id] ?? ""} onChange={(e) => setBilled({ ...billed, [u.id]: e.target.value })} /></td>
            <td><button onClick={() => run(async () => { await api(`/api/ai/unknown-calls/${u.id}/settle`, { body: { billed: true, actual_cost: billed[u.id] ? Number(billed[u.id]) : null } }); })}>{t("ai_billed")}</button>
              <button onClick={() => run(async () => { await api(`/api/ai/unknown-calls/${u.id}/settle`, { body: { billed: false } }); })}>{t("ai_not_billed")}</button></td></tr>)}</tbody></table></>}

      <h2>{t("ai_costs")}</h2>
      <div className="row"><label>days</label><select value={days} onChange={(e) => setDays(Number(e.target.value))}>{[1, 7, 30, 90, 365].map((d) => <option key={d}>{d}</option>)}</select></div>
      <div className="row" style={{ alignItems: "flex-start", flexWrap: "wrap" }}>
        <Group title="EN / RU" rows={bd.data?.by_locale} k="locale" />
        <Group title={t("ai_outcome")} rows={bd.data?.by_outcome} k="outcome" />
        <Group title="Provider" rows={bd.data?.by_provider} k="provider" />
        <Group title="Model" rows={bd.data?.by_model} k="model" />
        <Group title="Task" rows={bd.data?.by_task} k="task_type" />
        <Group title="Purpose" rows={bd.data?.by_purpose} k="purpose" />
      </div>
      <h3>{t("ai_accepted")}</h3>
      <table><thead><tr><th>locale</th><th>accepted chapters</th><th>cost per accepted chapter</th><th>accepted total</th><th>other chapters</th><th>other cost</th></tr></thead>
        <tbody>{acc.data?.by_locale.map((r: any) => <tr key={r.locale}><td>{r.locale}</td><td>{r.accepted_chapters}</td><td><b>{money(r.cost_per_accepted_chapter)}</b></td><td>{money(r.accepted_cost)}</td><td>{r.other_chapters}</td><td>{money(r.other_cost)}</td></tr>)}</tbody></table>

      <h2>{t("ai_circuits")}</h2>
      <table><thead><tr><th>key</th><th>state</th><th>failures</th><th>open until</th><th>last error</th><th></th></tr></thead>
        <tbody>{circ.data?.map((x) => <tr key={x.key}><td className="mono">{x.key}</td><td><Badge v={x.state} /></td><td>{x.consecutive_failures}</td><td>{x.open_until ? fmtDate(x.open_until) : "—"}</td><td className="muted">{x.last_error}</td>
          <td>{x.state !== "closed" && <button onClick={() => run(async () => { await api(`/api/ai/circuits/reset?key=${encodeURIComponent(x.key)}`, { body: {} }); })}>reset</button>}</td></tr>)}</tbody></table>

      <h2>{t("ai_events")}</h2>
      <table><thead><tr><th>when</th><th>kind</th><th>model</th><th>task</th><th>message</th></tr></thead>
        <tbody>{ev.data?.map((e) => <tr key={e.id}><td>{fmtDate(e.created_at)}</td><td><Badge v={e.kind} /></td><td>{e.provider} {e.model}</td><td>{e.task_type} {e.locale}</td><td className="muted">{e.message}</td></tr>)}</tbody></table>
    </>
  );
}
