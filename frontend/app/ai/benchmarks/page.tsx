"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Benchmarks() {
  const { t } = useT();
  const runs = useApi<any[]>("/api/ai/benchmarks");
  const cat = useApi<any>("/api/ai/catalog");
  const novels = useApi<any>("/api/novels?limit=200");
  const [f, setF] = useState<any>({ name: "", locales: ["ru", "en"], model_ids: [], novel_id: "", chapters: "1", custom_text: "", include_edit: true, judge_model_id: "", reasoning: "off" });
  const chapters = useApi<any[]>(f.novel_id ? `/api/novels/${f.novel_id}/chapters` : null, [f.novel_id]);
  const [err, setErr] = useState<string | null>(null);
  const models = (cat.data?.models || []).filter((m: any) => m.available !== false);
  const toggle = (k: string, v: string) => setF({ ...f, [k]: f[k].includes(v) ? f[k].filter((x: string) => x !== v) : [...f[k], v] });
  const create = async () => {
    setErr(null);
    try {
      const seqs = String(f.chapters).split(",").map((x: string) => Number(x.trim())).filter(Boolean);
      const chapter_ids = f.custom_text ? [] : (chapters.data || []).filter((c: any) => seqs.includes(c.sequence)).map((c: any) => c.id);
      await api("/api/ai/benchmarks", { body: { name: f.name || "comparison", locales: f.locales, model_ids: f.model_ids, chapter_ids,
        custom_text: f.custom_text || null, include_edit: f.include_edit, judge_model_id: f.judge_model_id || null, reasoning: f.reasoning } });
      runs.reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const novelList = Array.isArray(novels.data) ? novels.data : novels.data?.items || [];
  return (
    <>
      <h1>{t("benchmark_lab")}</h1>
      <div className="panel">
        <div className="muted">{t("bench_note")}</div>
        <div className="form-grid" style={{ marginTop: 8 }}>
          <div><label>name</label><input value={f.name} onChange={(e) => setF({ ...f, name: e.target.value })} /></div>
          <div><label>languages</label>{["ru", "en"].map((l) => <label key={l}><input type="checkbox" checked={f.locales.includes(l)} onChange={() => toggle("locales", l)} /> {l.toUpperCase()}</label>)}</div>
          <div><label>novel</label><select value={f.novel_id} onChange={(e) => setF({ ...f, novel_id: e.target.value })}><option value="">—</option>{novelList.map((n: any) => <option key={n.id} value={n.id}>{n.title_zh}</option>)}</select></div>
          <div><label>chapters (numbers, comma separated, max 5)</label><input value={f.chapters} onChange={(e) => setF({ ...f, chapters: e.target.value })} /></div>
          <div style={{ gridColumn: "1 / -1" }}><label>or authorized Chinese text (instead of chapters)</label><textarea rows={4} style={{ width: "100%" }} value={f.custom_text} onChange={(e) => setF({ ...f, custom_text: e.target.value })} /></div>
          <div style={{ gridColumn: "1 / -1" }}><label>models (1–8)</label><div className="row">{models.map((m: any) => <label key={m.id}><input type="checkbox" checked={f.model_ids.includes(m.id)} onChange={() => toggle("model_ids", m.id)} /> {m.provider}/{m.model_name}</label>)}</div></div>
          <div><label><input type="checkbox" checked={f.include_edit} onChange={(e) => setF({ ...f, include_edit: e.target.checked })} /> full processing (draft + literary edit)</label></div>
          <div><label>reasoning</label><select value={f.reasoning} onChange={(e) => setF({ ...f, reasoning: e.target.value })}>{["off", "default", "on"].map((k) => <option key={k}>{k}</option>)}</select></div>
          <div><label>judge model (scores criteria 1–6)</label><select value={f.judge_model_id} onChange={(e) => setF({ ...f, judge_model_id: e.target.value })}><option value="">none</option>{models.map((m: any) => <option key={m.id} value={m.id}>{m.provider}/{m.model_name}</option>)}</select></div>
        </div>
        <button className="primary" onClick={create} style={{ marginTop: 8 }}>{t("new_benchmark")}: {t("estimate_cost")}</button>
        <Err e={err || runs.error} />
      </div>
      <table><thead><tr><th>name</th><th>status</th><th>models</th><th>estimate</th><th>actual</th><th>created</th></tr></thead>
        <tbody>{runs.data?.map((r) => <tr key={r.id}><td><Link href={`/ai/benchmarks/${r.id}`}>{r.name}</Link></td><td><Badge v={r.status} /></td>
          <td>{r.model_ids.length} · {r.locales.join("+").toUpperCase()} · reasoning {r.reasoning}</td><td>${r.estimated_cost.toFixed(4)}</td><td>${r.actual_cost.toFixed(4)}</td><td>{fmtDate(r.created_at)}</td></tr>)}</tbody></table>
    </>
  );
}
