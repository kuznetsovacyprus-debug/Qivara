"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const EMPTY = { title_zh: "", title_ru: "", title_en: "", premiere_date: "", premiere_status: "unknown", source_novel_title_zh: "", source_novel_author_zh: "",
  relationship: "unknown", official_url: "", ev_kind: "official_credits", ev_url: "", credits_novel: false, credits_author: false };

export default function Dramas() {
  const { t } = useT();
  const [upcomingOnly, setUpcomingOnly] = useState(false);
  const { data, error, reload } = useApi<any[]>(`/api/v1/dramas${upcomingOnly ? "?upcoming_days=120" : ""}`);
  const [f, setF] = useState<any>(EMPTY);
  const [err, setErr] = useState<string | null>(null);
  const set = (k: string) => (e: any) => setF({ ...f, [k]: e.target.type === "checkbox" ? e.target.checked : e.target.value });
  const save = async () => {
    setErr(null);
    try {
      const body: any = { relationship: f.relationship, premiere_status: f.premiere_status, evidence: [] };
      for (const k of ["title_zh", "title_ru", "title_en", "premiere_date", "source_novel_title_zh", "source_novel_author_zh", "official_url"]) if (f[k]) body[k] = f[k];
      if (f.ev_url) body.evidence.push({ kind: f.ev_kind, url: f.ev_url, credits_novel: f.credits_novel, credits_author: f.credits_author });
      await api("/api/v1/dramas", { body }); setF(EMPTY); reload();
    } catch (e) { setErr((e as Error).message); }
  };
  return (
    <>
      <h1>{t("dramas")}</h1>
      <div className="panel">
        <label><input type="checkbox" checked={upcomingOnly} onChange={(e) => setUpcomingOnly(e.target.checked)} /> {t("upcoming")} (120 d)</label>
        <div className="muted">unverified → probable (novel title + author agree and an adaptation is claimed) → confirmed (official credits name novel and author). Same title with a different author is never linked.</div>
      </div>
      <table><thead><tr><th>drama</th><th>premiere</th><th>relationship</th><th>match</th><th>novel</th><th>evidence</th></tr></thead>
        <tbody>{data?.map((d) => <tr key={d.drama_id}><td>{d.title_ru || d.title_en}<div className="zh muted">{d.title_zh}</div></td>
          <td>{d.premiere_date || "—"} <Badge v={d.premiere_status} /></td><td>{d.relationship}</td><td><Badge v={d.match_status} /></td>
          <td className="zh">{d.source_novel_title_zh} {d.source_novel_author_zh && `· ${d.source_novel_author_zh}`}</td>
          <td>{d.evidence.map((e: any, i: number) => <div key={i} className="muted">{e.kind}{e.url && <> · <a href={e.url} target="_blank" rel="noreferrer">link</a></>}{e.note && ` · ${e.note}`}</div>)}</td></tr>)}</tbody></table>
      <h2>{t("add_drama")}</h2>
      <div className="panel">
        <div className="form-grid">
          {["title_zh", "title_ru", "title_en", "source_novel_title_zh", "source_novel_author_zh", "official_url"].map((k) => <div key={k}><label>{k}</label><input value={f[k]} onChange={set(k)} /></div>)}
          <div><label>premiere_date</label><input type="date" value={f.premiere_date} onChange={set("premiere_date")} /></div>
          <div><label>premiere_status</label><select value={f.premiere_status} onChange={set("premiere_status")}>{["unknown", "announced", "filming", "post_production", "scheduled", "airing", "aired", "cancelled"].map((x) => <option key={x}>{x}</option>)}</select></div>
          <div><label>relationship</label><select value={f.relationship} onChange={set("relationship")}>{["unknown", "confirmed_adaptation", "loose_inspiration", "original_screenplay"].map((x) => <option key={x}>{x}</option>)}</select></div>
          <div><label>evidence</label><select value={f.ev_kind} onChange={set("ev_kind")}>{["official_credits", "official_announcement", "publisher", "news", "database", "other"].map((x) => <option key={x}>{x}</option>)}</select>
            <input placeholder="evidence url" value={f.ev_url} onChange={set("ev_url")} />
            <label><input type="checkbox" checked={f.credits_novel} onChange={set("credits_novel")} /> names the novel</label>
            <label><input type="checkbox" checked={f.credits_author} onChange={set("credits_author")} /> names the author</label></div>
        </div>
        <button className="primary" onClick={save} style={{ marginTop: 8 }}>{t("add_drama")}</button>
        <Err e={err || error} />
      </div>
    </>
  );
}
