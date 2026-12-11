"use client";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function ChapterView({ params }: { params: Promise<{ id: string; cid: string }> }) {
  const { id, cid } = use(params);
  const { t } = useT();
  const [rev, setRev] = useState<number | null>(null);
  const { data: c, error, reload } = useApi<any>(`/api/novels/${id}/chapters/${cid}${rev ? `?revision=${rev}` : ""}`, [rev]);
  const [err, setErr] = useState<string | null>(null);
  if (!c) return <Err e={error} />;
  const review = async (decision: string) => {
    setErr(null);
    try { await api(`/api/v1/chapters/${cid}/review`, { body: { decision } }); reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <>
      <h1>{c.title_zh} <Badge v={c.status} /></h1>
      <div className="panel row">
        <span>{t("revision")}:</span>
        <select value={c.text?.revision ?? ""} onChange={(e) => setRev(Number(e.target.value))}>
          {c.revisions.map((r: any) => <option key={r.revision} value={r.revision}>r{r.revision} · {r.reason} · {fmtDate(r.created_at)}</option>)}
        </select>
        {c.text && c.revisions.find((r: any) => r.revision === c.text.revision)?.has_raw_html &&
          <a href={`/api/novels/${id}/chapters/${cid}/raw/${c.text.revision}`} target="_blank" rel="noreferrer">raw snapshot (text)</a>}
        <span className="muted">anomalies: {(c.anomalies || []).join(", ") || "none"}</span>
        <span>{t("validation")}: <Badge v={c.validation_state} /></span>
        {c.current_revision > 0 && <>
          <button onClick={() => review("approve")}>{t("approve_text")}</button>
          <button onClick={() => review("reject")}>{t("reject_text")}</button></>}
        <Err e={err} />
      </div>
      {c.revisions.filter((r: any) => r.diff_summary).map((r: any) => (
        <details key={r.revision} className="panel"><summary>Diff r{r.revision - 1} → r{r.revision}: {r.diff_summary.changes.length} change(s), Δ{r.diff_summary.char_delta} chars</summary>
          <pre>{JSON.stringify(r.diff_summary, null, 2)}</pre></details>))}
      <div className="panel zh">{c.text?.paragraphs.map((p: string, i: number) => <p key={i}>{p}</p>) ?? <span className="muted">Not fetched</span>}</div>
      <div className="muted mono">{c.text?.source_urls?.join(" · ")}</div>
    </>
  );
}
