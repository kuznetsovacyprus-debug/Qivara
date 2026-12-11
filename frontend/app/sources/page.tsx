"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Sources() {
  const { t } = useT();
  const { data, error, reload } = useApi<any[]>("/api/sources");
  const [f, setF] = useState<any>({ name: "", domain: "", base_url: "", collection_allowed: false, permission_evidence: "", rate_limit_per_minute: 20, monitor_interval_minutes: 360 });
  const [err, setErr] = useState<string | null>(null);
  async function create() {
    setErr(null);
    try { await api("/api/sources", { body: { ...f, base_url: f.base_url || null } }); reload(); setF({ ...f, name: "", domain: "" }); }
    catch (e) { setErr((e as Error).message); }
  }
  return (
    <>
      <h1>{t("sources")}</h1>
      <div className="panel">
        <div className="muted" style={{ marginBottom: 8 }}>New websites are added here with a declarative adapter (CSS/XPath rules) — no code changes. Collection requires recorded permission; paywalls, logins and CAPTCHAs are never bypassed.</div>
        <div className="form-grid">
          {["name", "domain", "base_url", "permission_evidence"].map((k) => <div key={k}><label>{k}</label><input value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></div>)}
          <div><label>rate_limit_per_minute</label><input type="number" value={f.rate_limit_per_minute} onChange={(e) => setF({ ...f, rate_limit_per_minute: Number(e.target.value) })} /></div>
          <div><label>monitor_interval_minutes</label><input type="number" value={f.monitor_interval_minutes} onChange={(e) => setF({ ...f, monitor_interval_minutes: Number(e.target.value) })} /></div>
          <div><label>collection_allowed</label><input type="checkbox" checked={f.collection_allowed} onChange={(e) => setF({ ...f, collection_allowed: e.target.checked })} /></div>
        </div>
        <button className="primary" style={{ marginTop: 10 }} onClick={create} disabled={!f.name || !f.domain}>{t("create")}</button>
        <Err e={err} />
      </div>
      <Err e={error} />
      <table><thead><tr><th>Name</th><th>Domain</th><th>{t("status")}</th><th>{t("health")}</th><th>Permission</th><th>Failures</th><th>Last success</th><th>Open reports</th></tr></thead>
        <tbody>{data?.map((s) => <tr key={s.id}><td><Link href={`/sources/${s.id}`}>{s.name}</Link></td><td className="mono">{s.domain}{s.is_candidate && <> <span className="badge">{t("candidate")}</span></>}</td><td><Badge v={s.status} /></td>
          <td><Badge v={s.health_status} />{s.blocked_reason && <div className="err">{s.blocked_reason}</div>}</td>
          <td>{s.collection_allowed ? "yes" : <span className="err">no</span>}</td><td>{s.consecutive_failures}</td><td>{fmtDate(s.last_success_at)}</td><td>{s.open_reports}</td></tr>)}</tbody></table>
    </>
  );
}
