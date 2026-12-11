"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const money = (x: any) => (x === null || x === undefined ? "—" : `$${Number(x).toFixed(x < 0.1 ? 3 : 2)}`);

function rules(r: any) {
  const out: string[] = [];
  if (r?.peak) out.push(`×${r.peak.multiplier} ${r.peak.utc_windows.map((w: string[]) => w.join("–")).join(", ")} UTC (Mon–Fri)`);
  if (r?.tiers) out.push(r.tiers.map((t: any) => `≤${Math.round(t.max_input_tokens / 1000)}K: ${t.input}/${t.output}`).join("; "));
  return out.join(" · ");
}

export default function AILab() {
  const { t } = useT();
  const cat = useApi<any>("/api/ai/catalog");
  const profiles = useApi<any[]>("/api/ai/profiles");
  const hist = useApi<any[]>("/api/ai/model-history?days=30");
  const prompts = useApi<any[]>("/api/ai/prompt-versions");
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const act = async (path: string) => {
    setErr(null); setBusy(true);
    try { await api(path, { body: {} }); cat.reload(); profiles.reload(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };
  const last = cat.data?.last_check;
  return (
    <>
      <h1>{t("ai_lab")}</h1>
      <div className="panel">
        <div className="row">
          <button onClick={() => act("/api/ai/catalog/seed")} disabled={busy}>{t("seed_catalog")}</button>
          <button className="primary" onClick={() => act("/api/ai/availability-check")} disabled={busy}>{t("check_availability")}</button>
          <span className="muted">active profile: <b>{cat.data?.active_profile || "—"}</b> · last check {last ? fmtDate(last.checked_at) : "—"}</span>
        </div>
        <div className="muted" style={{ marginTop: 6 }}>{t("ai_lab_note")}</div>
        <Err e={err || cat.error} />
      </div>
      {last && <div className="panel"><b>Providers</b>{last.providers.map((p: any) => <div key={p.provider}>
        {p.provider}: key <Badge v={p.key_configured ? "set" : "missing"} /> list <Badge v={p.ok ? "ok" : "failed"} /> {p.ok ? `${p.remote_count} models offered` : p.error}</div>)}</div>}
      <h2>Models and prices (USD per 1M tokens)</h2>
      <table><thead><tr><th>provider</th><th>model</th><th>tier</th><th>available</th><th>input</th><th>cached</th><th>output</th><th>price rules</th><th>checked</th></tr></thead>
        <tbody>{cat.data?.models.filter((m: any) => !m.is_mock).map((m: any) => <tr key={m.id}>
          <td>{m.provider}</td><td><b>{m.model_name}</b><div className="muted">{m.display_name}</div></td><td>{m.tier}</td>
          <td><Badge v={m.available === null ? "unchecked" : m.available ? "available" : "unavailable"} />{m.note && <div className="muted" style={{ maxWidth: 220 }}>{m.note}</div>}</td>
          <td>{money(m.input)}</td><td>{money(m.cached)}</td><td>{money(m.output)}</td><td className="muted">{rules(m.price_rules)}</td>
          <td className="muted">{m.price_checked_on} {m.price_source && <a href={m.price_source} target="_blank" rel="noreferrer">source</a>}</td></tr>)}</tbody></table>
      <h2>Production profiles</h2>
      <div className="row" style={{ alignItems: "flex-start" }}>{profiles.data?.map((p) => <div key={p.name} className="panel" style={{ flex: 1, minWidth: 300 }}>
        <h3>{p.title} {p.is_active && <Badge v="active" />}</h3><div className="muted">{p.description}</div>
        <table><tbody>{Object.entries(p.routes).map(([task, r]: any) => <tr key={task}><td>{task}</td>
          <td><b>{r.primary.model_name}</b> {r.primary.available === false && <Badge v="unavailable" />} <span className="muted">reasoning {r.reasoning}</span><div className="muted">→ {r.fallbacks.map((f: any) => f.model_name).join(" → ")}</div></td></tr>)}</tbody></table>
        <button onClick={() => act(`/api/ai/profiles/${p.name}/apply`)} disabled={busy || p.is_active}>{t("apply_profile")}</button>
        {p.applied_at && <div className="muted">applied {fmtDate(p.applied_at)} by {p.applied_by}</div>}
      </div>)}</div>
      <h2>Model usage history (30 days)</h2>
      <table><thead><tr><th>model</th><th>task</th><th>purpose</th><th>calls</th><th>failed</th><th>as fallback</th><th>input</th><th>cached</th><th>output</th><th>cost</th><th>avg ms</th></tr></thead>
        <tbody>{hist.data?.map((h, i) => <tr key={i}><td>{h.provider} / {h.model}</td><td>{h.task_type}</td><td>{h.purpose || "production"}</td><td>{h.calls}</td><td>{h.failed}</td><td>{h.as_fallback}</td>
          <td>{h.input_tokens}</td><td>{h.cached_input_tokens}</td><td>{h.output_tokens}</td><td>{money(h.cost)}</td><td>{h.avg_latency_ms ? Math.round(h.avg_latency_ms) : "—"}</td></tr>)}</tbody></table>
      <h2>Prompt versions</h2>
      <table><thead><tr><th>task</th><th>version</th><th>hash</th><th>uses</th><th>first</th><th>last</th></tr></thead>
        <tbody>{prompts.data?.map((p) => <tr key={p.id}><td>{p.task_type}</td><td>{p.prompt_version}</td><td title={p.system_text}><code>{p.sha256}</code></td><td>{p.uses}</td><td>{fmtDate(p.first_seen_at)}</td><td>{fmtDate(p.last_seen_at)}</td></tr>)}</tbody></table>
    </>
  );
}
