"use client";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function JobDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const { data: j, error, reload } = useApi<any>(`/api/jobs/${id}`);
  const [err, setErr] = useState<string | null>(null);
  const act = async (a: string) => { setErr(null); try { await api(`/api/jobs/${id}/${a}`, { body: {} }); reload(); } catch (e) { setErr((e as Error).message); } };
  if (!j) return <Err e={error} />;
  return (
    <>
      <h1>{j.job_type} <Badge v={j.status} /></h1>
      <div className="row panel">
        {["pause", "resume", "cancel", "restart"].map((a) => <button key={a} onClick={() => act(a)}>{t(a)}</button>)}
        <button onClick={reload}>{t("refresh")}</button><Err e={err} />
      </div>
      <div className="panel">
        <div>{t("attempts")}: {j.attempts}/{j.max_attempts} · queue {j.queue} · priority {j.priority}</div>
        <div className="mono">idempotency: {j.idempotency_key || "—"} · correlation: {j.correlation_id}</div>
        <div>Next run {fmtDate(j.next_run_at)} · finished {fmtDate(j.finished_at)}</div>
        {j.last_error && <div className="err">{j.last_error_code}: {j.last_error}</div>}
      </div>
      <div className="cols2">
        <div><h2>Payload</h2><pre>{JSON.stringify(j.payload, null, 2)}</pre></div>
        <div><h2>Result</h2><pre>{JSON.stringify(j.result ?? j.checkpoint, null, 2)}</pre></div>
      </div>
      <h2>Events</h2>
      <table><tbody>{j.events.map((e: any, i: number) => <tr key={i}><td>{fmtDate(e.at)}</td><td><Badge v={e.level} /></td><td>{e.event}</td><td>{e.message}</td><td className="mono">{Object.keys(e.data || {}).length ? JSON.stringify(e.data).slice(0, 300) : ""}</td></tr>)}</tbody></table>
    </>
  );
}
