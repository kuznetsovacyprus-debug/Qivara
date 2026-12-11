"use client";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Work() {
  const { id } = useParams<{ id: string }>();
  const { t } = useT();
  const { data: w, error, reload } = useApi<any>(`/api/v1/adaptation/works/${id}`);
  const [lc, setLc] = useState("en");
  const { data: cl } = useApi<any>(`/api/v1/adaptation/works/${id}/crosslinks?locale=${lc}`);
  const [mp, setMp] = useState("");
  const [note, setNote] = useState("");
  const [appr, setAppr] = useState<any>({ locale: "en", max_chapters: "" });
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); reload(); } catch (e) { setErr((e as Error).message); } };
  if (!w) return <Err e={error} />;
  const bd = w.priority_breakdown || {};
  return (
    <>
      <h1>{w.title_en || w.title_ru || w.title_zh} <span className="zh">{w.title_zh}</span></h1>
      <div className="panel">
        <div>work_id <code>{w.work_id}</code> · {w.author_zh} · <Badge v={w.original_status} /> · {w.collections.join(", ")}</div>
        <div>{t("priority")}: <b>{w.priority ?? "—"}</b> ({t("computed")} {w.priority_computed ?? "—"}, {t("coverage")} {w.priority_coverage != null ? Math.round(w.priority_coverage * 100) + "%" : "—"}, {w.priority_queue})
          {w.manual_priority_note && <span className="muted"> · {w.manual_priority_note}</span>}</div>
        <table><tbody>{Object.entries(bd).filter(([k]) => !k.startsWith("_")).map(([k, v]: any) => <tr key={k}><td>{k}</td><td>{v.weight}</td>
          <td>{v.known ? v.value : <span className="muted">{t("unknown")}</span>}</td><td className="muted">{v.evidence.join("; ")}</td></tr>)}</tbody></table>
        <div className="row"><input placeholder="0..100" value={mp} onChange={(e) => setMp(e.target.value)} style={{ width: 80 }} />
          <input placeholder={t("note")} value={note} onChange={(e) => setNote(e.target.value)} />
          <button onClick={() => run(async () => { await api(`/api/v1/adaptation/works/${id}/priority`, { method: "PUT", body: { manual_priority: mp === "" ? null : Number(mp), note } }); })}>{t("set_manual_priority")}</button></div>
      </div>
      <h2>{t("translation_approval")}</h2>
      <div className="panel">
        <div className="muted">{t("approval_note")}</div>
        <div>{JSON.stringify(w.translation_approval)}</div>
        <div className="row"><select value={appr.locale} onChange={(e) => setAppr({ ...appr, locale: e.target.value })}><option>en</option><option>ru</option></select>
          <input placeholder="max chapters (0 = withdraw)" value={appr.max_chapters} onChange={(e) => setAppr({ ...appr, max_chapters: e.target.value })} />
          <button onClick={() => run(async () => { await api(`/api/v1/adaptation/works/${id}/translation-approval`, { method: "PUT", body: { locale: appr.locale, max_chapters: Number(appr.max_chapters) || null } }); })}>{t("save")}</button></div>
      </div>
      <h2>{t("availability")}</h2>
      <table><tbody>{["en", "ru"].map((l) => <tr key={l}><td>{l}</td><td><Badge v={w.availability?.[l]?.state} /></td><td>ready {w.availability?.[l]?.ready_chapters} · published {w.availability?.[l]?.published_chapters}</td><td>{w.availability?.[l]?.url}</td></tr>)}</tbody></table>
      <h2>{t("work_adaptations")}</h2>
      <table><tbody>{w.adaptations.map((a: any) => <tr key={a.factory_drama_id}><td>{a.drama_id}</td><td>{a.kind}</td><td><Badge v={a.match_status} /></td><td>{a.relationship}</td></tr>)}</tbody></table>
      <h2>{t("premiere_plans")}</h2>
      {w.premiere_plans.map((p: any) => <div key={p.drama_id} className="panel"><Badge v={p.status} /> {t("premiere")} {p.plan.premiere_date || "—"} · {t("recommended_start")} {p.plan.recommended_start || "—"}
        {p.plan.estimate && <div className="muted">{p.plan.estimate.chapters} ch · ${p.plan.estimate.total_cost} · {p.plan.estimate.days} d · {Object.entries(p.plan.estimate.locales).map(([l, x]: any) => `${l}: ${x.basis}`).join(" | ")}</div>}
        <div className="muted">rights: {Object.entries(p.plan.rights).map(([l, r]: any) => `${l} ${r.allowed ? "✓" : "✕ " + r.reasons.join(", ")}`).join(" · ")}</div></div>)}
      <h2>SEO</h2>
      <table><tbody>{w.seo.map((s: any) => <tr key={s.key + s.locale}><td>{s.locale}</td><td>{s.query}</td><td><Badge v={s.status} /></td><td className="muted">{s.missing.join(", ")}</td><td className="muted">{s.canonical_url}</td></tr>)}</tbody></table>
      <h2>{t("crosslinks")}</h2>
      <select value={lc} onChange={(e) => setLc(e.target.value)}><option>en</option><option>ru</option></select>
      <pre style={{ whiteSpace: "pre-wrap" }}>{JSON.stringify(cl?.blocks, null, 1)}</pre>
      <h2>{t("analytics")}</h2>
      <pre>{JSON.stringify(w.analytics, null, 1)}</pre>
      <h2>{t("members")}</h2>
      <table><tbody>{w.members.map((m: any, i: number) => <tr key={i}><td>{m.kind}</td><td>{m.system}</td><td>{m.ref_id}</td><td>{m.locale}</td><td>{m.status}</td><td>{m.title}</td></tr>)}</tbody></table>
      <Err e={err} />
    </>
  );
}
