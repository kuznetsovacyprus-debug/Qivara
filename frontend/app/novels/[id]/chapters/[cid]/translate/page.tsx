"use client";
import Link from "next/link";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function ParallelEditor({ params }: { params: Promise<{ id: string; cid: string }> }) {
  const { id, cid } = use(params);
  const { t } = useT();
  const [editLoc, setEditLoc] = useState<"ru" | "en">("ru");
  const [edits, setEdits] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const ru = useApi<any>(`/api/v1/chapters/${cid}/translations/ru`);
  const en = useApi<any>(`/api/v1/chapters/${cid}/translations/en`);
  const cur = editLoc === "ru" ? ru : en;
  const src = (ru.data || en.data)?.source_blocks || [];
  const byId = (d: any) => Object.fromEntries((d?.blocks || []).map((b: any) => [b.block_id, b]));
  const ruB = byId(ru.data), enB = byId(en.data);
  const flagged = new Set<string>((cur.data?.revision?.findings || []).map((f: any) => f.block_id));
  const save = async () => {
    setErr(null);
    try { await api(`/api/v1/chapters/${cid}/translations/${editLoc}/edit`, { body: { blocks: edits } }); setEdits({}); cur.reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  const ch = (ru.data || en.data)?.chapter;
  return (
    <>
      <h1>{t("parallel_editor")} {ch && <span className="zh">#{ch.sequence} {ch.title_zh}</span>} <Link href={`/novels/${id}/translations`} className="muted">←</Link></h1>
      <div className="panel">
        <div className="row">
          {[["ru", ru.data], ["en", en.data]].map(([l, d]: any) => <span key={l}><b>{l.toUpperCase()}</b> <Badge v={d?.status} /> {d?.revision && <span className="muted">v{d.revision.version} {d.revision.stage} · {d.revision.model}{d.revision.is_mock ? " (mock)" : ""}</span>}</span>)}
          <label>edit <select value={editLoc} onChange={(e) => { setEditLoc(e.target.value as any); setEdits({}); }}><option>ru</option><option>en</option></select></label>
          <button className="primary" disabled={!Object.keys(edits).length} onClick={save}>{t("save_edits")} ({Object.keys(edits).length})</button>
        </div>
        {cur.data?.reason && <div className="muted">{cur.data.reason}</div>}
        {!!cur.data?.blockers?.length && <div><b>{t("findings")}:</b> {cur.data.blockers.slice(0, 20).map((b: any, i: number) => <span key={i}> <Badge v={b.code || b.kind} /> {b.expected || b.name_zh || b.surface || ""}</span>)}</div>}
        <Err e={err || ru.error || en.error} />
      </div>
      <table className="parallel"><thead><tr><th style={{ width: "30%" }}>中文</th><th style={{ width: "35%" }}>RU</th><th style={{ width: "35%" }}>EN</th></tr></thead>
        <tbody>{src.map((b: any) => {
          const cell = (l: "ru" | "en", m: any) => l === editLoc
            ? <textarea rows={Math.max(3, Math.ceil(((edits[b.block_id] ?? m[b.block_id]?.text) || "").length / 60))} style={{ width: "100%", borderColor: flagged.has(b.block_id) ? "#c33" : undefined }}
                value={edits[b.block_id] ?? m[b.block_id]?.text ?? ""} onChange={(e) => setEdits({ ...edits, [b.block_id]: e.target.value })} />
            : <div style={{ whiteSpace: "pre-wrap" }}>{m[b.block_id]?.text ?? <span className="muted">—</span>}</div>;
          return <tr key={b.block_id}><td className="zh" style={{ whiteSpace: "pre-wrap" }}>{b.text}</td><td>{cell("ru", ruB)}</td><td>{cell("en", enB)}</td></tr>;
        })}</tbody></table>
      <h2>{editLoc.toUpperCase()} revisions</h2>
      <table><thead><tr><th>v</th><th>stage</th><th>status</th><th>model</th><th>glossary</th><th>cost</th><th>findings</th><th>by</th><th>at</th></tr></thead>
        <tbody>{cur.data?.revisions.map((r: any) => <tr key={r.id}><td>{r.version}</td><td>{r.stage}</td><td><Badge v={r.status} /></td>
          <td>{r.model}{r.is_mock && " (mock)"}</td><td>v{r.glossary_version}</td><td>{r.cost?.toFixed(4)}</td><td>{r.findings.length}</td><td>{r.created_by}</td><td>{fmtDate(r.created_at)}</td></tr>)}</tbody></table>
    </>
  );
}
