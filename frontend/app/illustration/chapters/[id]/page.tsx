"use client";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function ChapterMatching() {
  const { id } = useParams<{ id: string }>();
  const { t } = useT();
  const { data: ch, error, reload } = useApi<any>(`/api/v1/illustration/chapters/${id}`);
  const [err, setErr] = useState<string | null>(null);
  const act = async (sid: string, a: string, body?: any) => { setErr(null); try { await api(`/api/v1/illustration/slots/${sid}/${a}`, { method: "POST", body }); reload(); } catch (e) { setErr((e as Error).message); } };
  if (!ch) return <Err e={error} />;
  return (
    <>
      <h1>{t("il_matching")} · ch. {ch.sequence} <span className="zh">{ch.title_zh}</span></h1>
      <Err e={err} />
      {ch.slots.map((s: any) => (
        <div key={s.id} className="panel">
          <div><Badge v={s.status} /> {s.key_event ? "★ " : ""}<span className="zh">{s.event_zh}</span> <span className="muted">after {s.after_block_id} · unlock ch. {s.spoiler_unlock_chapter}</span></div>
          <div className="muted zh">{s.scene?.visual_zh} · {s.scene?.location} · {s.scene?.emotion}</div>
          <div className="muted">EN: {s.alt_en} · RU: {s.alt_ru}</div>
          {s.image && <div>{t("il_source")}: {s.image.origin} {s.image.source?.adapter} · {s.match_type} {s.match_score != null && Math.round(s.match_score * 100) + "%"}</div>}
          <table><thead><tr><th>{t("il_score")}</th><th></th><th>type</th><th>rights</th><th>components</th><th></th></tr></thead>
            <tbody>{s.candidates.map((c: any) => <tr key={c.media_ref_id}>
              <td>{Math.round(c.score * 100)}%</td>
              <td>{c.image?.preview ? <img src={c.image.preview} alt="" style={{ width: 140 }} /> : <span className="zh">{c.image?.caption}</span>}</td>
              <td>{c.match_type}</td><td>{c.rights_ok ? "✓" : "✕ " + c.rights_reason}</td>
              <td className="muted">{Object.entries(c.components).map(([k, v]) => `${k} ${v ?? "?"}`).join(" · ")}</td>
              <td><button onClick={() => act(s.id, "replace", { media_ref_id: c.media_ref_id, match_type: c.match_type })}>{t("il_replace")}</button></td></tr>)}</tbody></table>
          <div className="row">
            {s.status === "pending_review" && <button onClick={() => act(s.id, "approve")}>{t("il_approve")}</button>}
            {s.image && <button onClick={() => act(s.id, "reject", { reason: prompt("reason?") || "" })}>{t("il_reject")}</button>}
            <button onClick={() => act(s.id, "rematch")}>{t("il_rematch")}</button>
            <button onClick={() => act(s.id, "research")}>{t("il_research")}</button>
            <button onClick={() => act(s.id, "generate")}>{t("il_generate")}</button>
          </div>
        </div>
      ))}
      <h2>Website placements</h2>
      <pre>{JSON.stringify(ch.placements, null, 1)}</pre>
    </>
  );
}
