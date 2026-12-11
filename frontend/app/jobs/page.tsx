"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Jobs() {
  const { t } = useT();
  const [status, setStatus] = useState("");
  const { data, error, reload } = useApi<any>(`/api/jobs?limit=200${status ? `&status=${status}` : ""}`, [status]);
  const { data: stats } = useApi<any>("/api/jobs/stats");
  const [msg, setMsg] = useState<string | null>(null);
  return (
    <>
      <h1>{t("jobs")}</h1>
      <div className="row panel">
        <select value={status} onChange={(e) => setStatus(e.target.value)}>
          <option value="">all</option>
          {["queued", "running", "retry_scheduled", "paused", "succeeded", "failed", "dead_letter", "cancelled"].map((s) => <option key={s}>{s}</option>)}
        </select>
        <button onClick={reload}>{t("refresh")}</button>
        <button onClick={async () => { const j = await api("/api/jobs/diagnostic", { body: { fail_times: 1 } }); setMsg(`diagnostic job ${j.id} queued`); reload(); }}>{t("diagnostic")}</button>
        {msg && <span className="muted">{msg}</span>}
      </div>
      {stats && <div className="row" style={{ marginBottom: 12 }}>{Object.entries(stats).map(([q, s]: any) => <span key={q} className="badge">{q}: {Object.entries(s).map(([k, v]) => `${k} ${v}`).join(", ")}</span>)}</div>}
      <Err e={error} />
      <table><thead><tr><th>{t("type")}</th><th>{t("status")}</th><th>{t("attempts")}</th><th>{t("error")}</th><th>{t("created")}</th><th>Next run</th></tr></thead>
        <tbody>{data?.items.map((j: any) => (
          <tr key={j.id}><td><Link href={`/jobs/${j.id}`}>{j.job_type}</Link><div className="muted mono">{j.queue}</div></td>
            <td><Badge v={j.status} />{j.control_request && <span className="muted"> ({j.control_request} requested)</span>}</td>
            <td>{j.attempts}/{j.max_attempts}</td><td className="err">{j.last_error_code}</td><td>{fmtDate(j.created_at)}</td><td>{fmtDate(j.next_run_at)}</td></tr>
        ))}</tbody></table>
      <div className="muted">{data?.total} total</div>
    </>
  );
}
