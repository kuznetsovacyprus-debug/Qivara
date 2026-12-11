"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Novels() {
  const { t } = useT();
  const { data, error, reload } = useApi<any[]>("/api/novels");
  const [url, setUrl] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [file, setFile] = useState<File | null>(null);
  const [evidence, setEvidence] = useState("");
  async function add() {
    setErr(null); setMsg(null);
    try { const r = await api("/api/novels", { body: { url } }); setMsg(r.created ? `Import job ${r.job_id} queued` : "Novel already exists"); setUrl(""); reload(); }
    catch (e) { setErr((e as Error).message); }
  }
  async function upload() {
    if (!file) return;
    const fd = new FormData(); fd.append("file", file); fd.append("evidence_ref", evidence);
    try { const r = await api("/api/novels/import-file", { form: fd }); setMsg(`Imported ${r.chapters} chapters`); reload(); }
    catch (e) { setErr((e as Error).message); }
  }
  return (
    <>
      <h1>{t("novels")}</h1>
      <div className="panel">
        <label>{t("add_novel")}</label>
        <div className="row"><input style={{ flex: 1 }} value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://…" /><button className="primary" onClick={add} disabled={!url}>{t("add")}</button></div>
        <label style={{ marginTop: 10 }}>{t("import_file")}</label>
        <div className="row"><input type="file" accept=".txt,.epub,.json" onChange={(e) => setFile(e.target.files?.[0] || null)} />
          <input style={{ flex: 1 }} placeholder={t("evidence_ref")} value={evidence} onChange={(e) => setEvidence(e.target.value)} />
          <button onClick={upload} disabled={!file || !evidence.trim()}>{t("add")}</button></div>
        {msg && <div className="muted">{msg}</div>}<Err e={err} />
      </div>
      <Err e={error} />
      <table><thead><tr><th>{t("title")}</th><th>{t("author")}</th><th>{t("status")}</th><th>{t("chapters")}</th><th>{t("rights")}</th><th>{t("monitoring")}</th></tr></thead>
        <tbody>{data?.map((n) => (
          <tr key={n.id}><td><Link href={`/novels/${n.id}`}>{n.title_zh || n.source_url}</Link></td><td>{n.author_zh}</td>
            <td><Badge v={n.import_status} /> <Badge v={n.publication_status} /></td>
            <td>{Object.entries(n.chapter_status_counts || {}).map(([k, v]) => `${k}: ${v}`).join(", ")}</td>
            <td><Badge v={n.rights_status || "none"} /></td><td>{n.monitoring_enabled ? "on" : "off"}</td></tr>
        ))}</tbody></table>
    </>
  );
}
