"use client";
import Link from "next/link";
import { use, useState } from "react";
import { NovelAdaptationsBlock } from "@/components/AdaptationBlocks";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const empty = { status: "pending", rights_holder: "", evidence_ref: "", locales: "ru,en", territories: "WORLD",
  formats: "web", commercial_allowed: false, text_ingestion_allowed: false, valid_from: "", valid_until: "", notes: "" };

export default function NovelDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const { data: n, error, reload } = useApi<any>(`/api/novels/${id}`);
  const { data: chapters, reload: reloadCh } = useApi<any[]>(`/api/novels/${id}/chapters`);
  const { data: rights, reload: reloadR } = useApi<any[]>(`/api/novels/${id}/rights`);
  const { data: reports } = useApi<any[]>(`/api/sources/-/reports?novel_id=${id}`);
  const [form, setForm] = useState<any>(empty);
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const cur = rights?.[0];

  async function sync(recheck: boolean) {
    try { const r = await api(`/api/novels/${id}/sync`, { body: { recheck } }); setMsg(`job ${r.job_id}${r.duplicate ? " (already running)" : ""}`); }
    catch (e) { setErr((e as Error).message); }
  }
  async function saveRights() {
    setErr(null);
    const split = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
    const body: any = { ...form, locales: split(form.locales), territories: split(form.territories), formats: split(form.formats) };
    for (const k of ["valid_from", "valid_until"]) if (!body[k]) body[k] = null;
    try { await api(`/api/novels/${id}/rights`, { body }); reloadR(); reload(); } catch (e) { setErr((e as Error).message); }
  }
  if (!n) return <Err e={error} />;
  return (
    <>
      <h1>{n.title_zh} <span className="muted">{n.author_zh}</span></h1>
      <div className="panel">
        <div className="row"><Badge v={n.import_status} /><Badge v={n.publication_status} /> <span className="muted">source: {n.source?.domain || "file import"}</span>
          {n.source_url && <a href={n.source_url} target="_blank" rel="noreferrer noopener">{n.source_url}</a>}</div>
        <p>{n.description_zh}</p>
        <div className="muted">Genres: {(n.genres_zh || []).join(", ")} · checked {fmtDate(n.last_checked_at)} · next {fmtDate(n.next_check_at)}</div>
        <div className="row" style={{ marginTop: 8 }}>
          <button onClick={() => sync(false)} disabled={!n.source}>{t("sync")}</button>
          <Link href={`/novels/${id}/memory`}><button>{t("memory")}</button></Link>
          <Link href={`/novels/${id}/translations`}><button>{t("translations")}</button></Link>
          <button onClick={() => sync(true)} disabled={!n.source}>{t("recheck")}</button>
          <button onClick={async () => { await api(`/api/novels/${id}`, { method: "PATCH", body: { monitoring_enabled: !n.monitoring_enabled } }); reload(); }}>
            {t("monitoring")}: {n.monitoring_enabled ? "on" : "off"}</button>
          <button onClick={() => { reload(); reloadCh(); }}>{t("refresh")}</button>
          {msg && <span className="muted">{msg}</span>}
        </div>
        {(n.numbering?.gaps?.length > 0 || n.numbering?.duplicates?.length > 0) &&
          <div className="err">Numbering: missing {JSON.stringify(n.numbering.gaps)} duplicates {JSON.stringify(n.numbering.duplicates)}</div>}
        <Err e={err} />
      </div>

      <NovelAdaptationsBlock novelId={id} />

      <h2>{t("rights")}</h2>
      <div className="panel">
        {cur ? <div className="row"><Badge v={cur.status} /> v{cur.version} · {cur.locales.join("/")} · {cur.formats.join("/")} · {cur.territories.join("/")} · commercial: {String(cur.commercial_allowed)} · text: {String(cur.text_ingestion_allowed)} · until {cur.valid_until || "∞"} · evidence: {cur.evidence_ref || "—"}</div>
          : <div className="err">No rights record: publication and export are blocked.</div>}
        <div className="form-grid" style={{ marginTop: 10 }}>
          <div><label>status</label><select value={form.status} onChange={(e) => setForm({ ...form, status: e.target.value })}>{["pending", "approved", "revoked", "expired"].map((s) => <option key={s}>{s}</option>)}</select></div>
          {["rights_holder", "evidence_ref", "locales", "territories", "formats", "valid_from", "valid_until", "notes"].map((k) => (
            <div key={k}><label>{k}</label><input type={k.startsWith("valid") ? "date" : "text"} value={form[k]} onChange={(e) => setForm({ ...form, [k]: e.target.value })} /></div>))}
          <div><label>commercial_allowed</label><input type="checkbox" checked={form.commercial_allowed} onChange={(e) => setForm({ ...form, commercial_allowed: e.target.checked })} /></div>
          <div><label>{t("text_ingestion_allowed")}</label><input type="checkbox" checked={form.text_ingestion_allowed} onChange={(e) => setForm({ ...form, text_ingestion_allowed: e.target.checked })} /></div>
        </div>
        <button className="primary" style={{ marginTop: 10 }} onClick={saveRights}>{t("save")} (new version)</button>
        {rights && rights.length > 1 && <details><summary>History ({rights.length})</summary>
          <table><tbody>{rights.map((r) => <tr key={r.id}><td>v{r.version}</td><td><Badge v={r.status} /></td><td>{r.changed_by}</td><td>{fmtDate(r.created_at)}</td></tr>)}</tbody></table></details>}
      </div>

      <h2>{t("chapters")} ({chapters?.length ?? 0})</h2>
      <table><thead><tr><th>#</th><th>{t("title")}</th><th>{t("status")}</th><th>{t("revision")}</th><th>chars</th><th>anomalies</th></tr></thead>
        <tbody>{chapters?.map((c) => (
          <tr key={c.id}><td>{c.sequence}</td><td><Link href={`/novels/${id}/chapters/${c.id}`}>{c.title_zh}</Link><div className="muted">{c.volume_title_zh}</div></td>
            <td><Badge v={c.status} />{c.is_paid_or_locked && <span className="badge">locked</span>}</td><td>{c.current_revision}</td><td>{c.char_count}</td>
            <td>{(c.anomalies || []).join(", ")}{c.last_error && <div className="err">{c.last_error}</div>}</td></tr>))}</tbody></table>

      <h2>{t("reports")}</h2>
      <table><tbody>{reports?.map((r) => <tr key={r.id}><td>{fmtDate(r.created_at)}</td><td><Badge v={r.severity} /></td><td>{r.kind}</td><td>{r.message}</td></tr>)}</tbody></table>
    </>
  );
}
