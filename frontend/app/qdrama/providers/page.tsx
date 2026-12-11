"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

function ProviderRow({ p, onSaved }: { p: any; onSaved: () => void }) {
  const [open, setOpen] = useState(false);
  const [f, setF] = useState<any>({ credential: "", priority: p.priority, daily_unit_budget: p.daily_unit_budget ?? "", hosts: (p.allowed_embed_hosts || []).join(", "),
    rights_status: p.rights_status, rights_evidence: p.rights_evidence || "", docs_url: p.docs_url || "", config: JSON.stringify(p.config || {}, null, 2) });
  const [err, setErr] = useState<string | null>(null);
  const patch = async (body: any) => { setErr(null); try { await api(`/api/v1/drama/providers/${p.id}`, { method: "PATCH", body }); onSaved(); } catch (e) { setErr((e as Error).message); } };
  const save = async () => {
    let config;
    try { config = JSON.parse(f.config || "{}"); } catch { setErr("config: invalid JSON"); return; }
    const body: any = { priority: Number(f.priority), daily_unit_budget: f.daily_unit_budget === "" ? null : Number(f.daily_unit_budget),
      allowed_embed_hosts: f.hosts.split(",").map((x: string) => x.trim()).filter(Boolean), rights_status: f.rights_status,
      rights_evidence: f.rights_evidence || null, docs_url: f.docs_url || null, config };
    if (f.credential) body.credential = f.credential;
    await patch(body); setF({ ...f, credential: "" });
  };
  return (
    <>
      <tr>
        <td><b>{p.name}</b> {p.is_mock && <span className="badge b-mock">MOCK</span>}<div className="muted mono">{p.slug} · {p.adapter} · {p.kind} · {p.segment}</div></td>
        <td><Badge v={p.readiness.status} /><div className="muted" style={{ maxWidth: 420, whiteSpace: "normal" }}>{p.readiness.reason}</div></td>
        <td>{p.docs_status}{p.docs_url && <> · <a href={p.docs_url} target="_blank" rel="noreferrer">docs</a></>}<div className="muted">{p.docs_checked_at}</div></td>
        <td>{p.credential_stored ? "stored (encrypted)" : p.credential_env ? <span className="mono">env {p.credential_env}</span> : "—"}</td>
        <td>{p.rights_status}</td><td>{p.priority}</td>
        <td><div className="row">
          <button onClick={() => patch({ enabled: !p.enabled })}>{p.enabled ? "disable" : "enable"}</button>
          <button onClick={() => setOpen(!open)}>settings</button></div></td>
      </tr>
      {open && <tr><td colSpan={7}>
        <div className="muted" style={{ whiteSpace: "pre-wrap", marginBottom: 8 }}>{p.notes}</div>
        <div className="form-grid">
          <div><label>API key / token (write-only)</label><input type="password" autoComplete="off" value={f.credential} onChange={(e) => setF({ ...f, credential: e.target.value })} /></div>
          <div><label>priority (lower first)</label><input value={f.priority} onChange={(e) => setF({ ...f, priority: e.target.value })} /></div>
          <div><label>daily unit budget</label><input value={f.daily_unit_budget} onChange={(e) => setF({ ...f, daily_unit_budget: e.target.value })} /></div>
          <div><label>allowed embed hosts</label><input value={f.hosts} onChange={(e) => setF({ ...f, hosts: e.target.value })} /></div>
          <div><label>rights status</label><select value={f.rights_status} onChange={(e) => setF({ ...f, rights_status: e.target.value })}>{["assumed", "confirmed", "denied", "unknown"].map((x) => <option key={x}>{x}</option>)}</select></div>
          <div><label>rights evidence</label><input value={f.rights_evidence} onChange={(e) => setF({ ...f, rights_evidence: e.target.value })} /></div>
          <div><label>docs URL</label><input value={f.docs_url} onChange={(e) => setF({ ...f, docs_url: e.target.value })} /></div>
        </div>
        <label style={{ marginTop: 8 }}>config (JSON, no secrets)</label><textarea rows={6} value={f.config} onChange={(e) => setF({ ...f, config: e.target.value })} />
        {p.credential_stored && <button className="danger" onClick={() => patch({ clear_credential: true })}>remove stored key</button>}
        <button className="primary" onClick={save} style={{ marginLeft: 8 }}>save</button>
        <Err e={err} />
      </td></tr>}
    </>
  );
}

export default function QDramaProviders() {
  const { t } = useT();
  const { data, error, reload } = useApi<any>("/api/v1/drama/providers");
  const seed = async () => { await api("/api/v1/drama/providers/seed", { method: "POST" }); reload(); };
  return (
    <>
      <h1>{t("qd_providers")}</h1>
      <div className="note">{t("qd_providers_note")}</div>
      <div className="row" style={{ marginBottom: 8 }}><button onClick={seed}>seed provider list</button>
        <span className="muted mono">CSP frame-src: {(data?.frame_src || []).join(" ") || "—"}</span></div>
      <Err e={error} />
      <table><thead><tr><th>provider</th><th>readiness</th><th>docs</th><th>key</th><th>rights</th><th>priority</th><th></th></tr></thead>
        <tbody>{data?.items?.map((p: any) => <ProviderRow key={p.id} p={p} onSaved={reload} />)}</tbody></table>
    </>
  );
}
