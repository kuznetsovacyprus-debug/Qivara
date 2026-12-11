"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const MODES = ["test_10", "metadata_only", "all", "monitoring"];

function Estimate({ e }: { e: any }) {
  if (!e) return null;
  const cost = e.downstream_cost || {};
  const gates = e.gates || {};
  return (
    <div className="muted">
      listed {e.chapters_listed ?? "?"} · to fetch {e.chapters_to_fetch ?? "?"} · ~{e.est_chars ?? "?"} chars ({e.chars_basis})
      {" · "}AI cost estimate: {cost.total ?? "no route/price configured"}
      {e.locked_in_range?.length ? <> · locked in range: {e.locked_in_range.join(", ")}</> : null}
      {Object.entries(gates).map(([k, g]: [string, any]) => !g.allowed && <div key={k} className="err">{k}: {(g.reasons || []).join("; ")}</div>)}
    </div>
  );
}

export default function Imports() {
  const { t } = useT();
  const novels = useApi<any[]>("/api/novels");
  const { data, error, reload } = useApi<any[]>("/api/v1/imports");
  const [f, setF] = useState<any>({ novel_id: "", mode: "test_10", dry_run: true, priority: 100, chapter_limit: "" });
  const [err, setErr] = useState<string | null>(null);
  const [last, setLast] = useState<any>(null);
  const [csv, setCsv] = useState<File | null>(null);
  const [bulk, setBulk] = useState<any>(null);

  async function uploadCsv() {
    if (!csv) return;
    setErr(null);
    const fd = new FormData(); fd.append("file", csv); fd.append("mode", f.mode); fd.append("dry_run", String(f.dry_run));
    try { setBulk(await api("/api/v1/imports/bulk", { form: fd })); reload(); }
    catch (e) { setErr((e as Error).message); }
  }

  async function start() {
    setErr(null);
    try {
      const body = { ...f, chapter_limit: f.chapter_limit ? Number(f.chapter_limit) : null, idempotency_key: crypto.randomUUID() };
      setLast(await api("/api/v1/imports", { body }));
      reload();
    } catch (e) { setErr((e as Error).message); }
  }
  async function control(id: string, action: string) {
    setErr(null);
    try { await api(`/api/v1/imports/${id}/${action}`, { method: "POST" }); reload(); }
    catch (e) { setErr((e as Error).message); }
  }

  return (
    <>
      <h1>{t("imports")}</h1>
      <div className="panel">
        <div className="muted" style={{ marginBottom: 8 }}>
          Policy and rights gates are checked before any request. A dry run reads only metadata and the table of contents and shows the estimate. No AI calls are made by an import.
        </div>
        <div className="form-grid">
          <div><label>{t("novels")}</label>
            <select value={f.novel_id} onChange={(e) => setF({ ...f, novel_id: e.target.value })}>
              <option value="">—</option>
              {novels.data?.filter((n) => n.source_id).map((n) => <option key={n.id} value={n.id}>{n.title_zh || n.source_url}</option>)}
            </select></div>
          <div><label>{t("mode")}</label>
            <select value={f.mode} onChange={(e) => setF({ ...f, mode: e.target.value })}>
              {MODES.map((m) => <option key={m} value={m}>{t(`m_${m}`)}</option>)}
            </select></div>
          <div><label>{t("priority")}</label><input type="number" min={0} max={1000} value={f.priority} onChange={(e) => setF({ ...f, priority: Number(e.target.value) })} /></div>
          <div><label>{t("chapter_limit")}</label><input type="number" min={1} value={f.chapter_limit} onChange={(e) => setF({ ...f, chapter_limit: e.target.value })} /></div>
          <div><label>{t("dry_run")}</label><input type="checkbox" checked={f.dry_run} onChange={(e) => setF({ ...f, dry_run: e.target.checked })} /></div>
        </div>
        <button className="primary" style={{ marginTop: 10 }} onClick={start} disabled={!f.novel_id}>{t("start_import")}</button>
        {last && <div style={{ marginTop: 8 }}><Badge v={last.status} /> <Estimate e={last.estimate} /></div>}
        <label style={{ marginTop: 12 }}>{t("bulk_csv")}</label>
        <div className="row"><input type="file" accept=".csv,text/csv" onChange={(e) => setCsv(e.target.files?.[0] || null)} />
          <button onClick={uploadCsv} disabled={!csv}>{t("add")}</button></div>
        {bulk && <table><tbody>{bulk.rows.map((r: any) => <tr key={r.line}><td>{r.line}</td><td className="mono">{r.url}</td>
          <td>{r.ok ? <Badge v={r.status} /> : <span className="err">{r.error}</span>}</td></tr>)}</tbody></table>}
        <Err e={err} />
      </div>
      <div className="row"><button onClick={reload}>{t("refresh")}</button></div>
      <Err e={error} />
      <table><thead><tr><th>{t("created")}</th><th>{t("novels")}</th><th>{t("mode")}</th><th>{t("status")}</th><th>{t("priority")}</th><th>{t("estimate")} / progress</th><th>{t("actions")}</th></tr></thead>
        <tbody>{data?.map((r) => (
          <tr key={r.id}>
            <td>{fmtDate(r.created_at)}<div className="muted">{r.requested_by}</div></td>
            <td><Link href={`/novels/${r.novel_id}`}>{r.novel_title || r.novel_id}</Link></td>
            <td>{t(`m_${r.mode}`)}{r.dry_run && <> <span className="badge">dry run</span></>}</td>
            <td><Badge v={r.status} />{r.error && <div className="err">{r.error}</div>}</td>
            <td>{r.priority}</td>
            <td><Estimate e={r.estimate} />
              {r.counts?.jobs && <div className="mono">{Object.entries(r.counts.jobs).map(([k, v]) => `${k}: ${v}`).join(", ")}</div>}
              {r.job_id && <Link href={`/jobs/${r.job_id}`}>job</Link>}</td>
            <td>
              {["pending", "running"].includes(r.status) && <button onClick={() => control(r.id, "pause")}>{t("pause")}</button>}
              {r.status === "paused" && <button onClick={() => control(r.id, "resume")}>{t("resume")}</button>}
              {["pending", "running", "paused"].includes(r.status) && <button onClick={() => control(r.id, "cancel")}>{t("cancel")}</button>}
            </td>
          </tr>))}</tbody></table>
    </>
  );
}
