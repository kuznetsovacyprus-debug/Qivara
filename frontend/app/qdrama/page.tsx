"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const EMPTY = { title_ru: "", title_en: "", title_original: "", drama_type: "long", country: "CN", year: "", tmdb_id: "", episode_count: "" };

export default function QDramaCatalog() {
  const { t } = useT();
  const [q, setQ] = useState("");
  const [type, setType] = useState("");
  const { data, error, reload } = useApi<any>(`/api/v1/drama/dramas?limit=2000${type ? `&type=${type}` : ""}${q ? `&q=${encodeURIComponent(q)}` : ""}`);
  const imports = useApi<any>("/api/v1/drama/imports");
  const [file, setFile] = useState<File | null>(null);
  const [dflt, setDflt] = useState({ drama_type: "long", country: "CN", year: "2026", title_field: "title_ru" });
  const [res, setRes] = useState<any>(null);
  const [f, setF] = useState<any>(EMPTY);
  const [err, setErr] = useState<string | null>(null);

  const upload = async () => {
    if (!file) return;
    setErr(null);
    const form = new FormData();
    form.append("file", file);
    form.append("defaults", JSON.stringify({ ...dflt, year: dflt.year ? Number(dflt.year) : null, year_verified: false }));
    try { setRes(await api("/api/v1/drama/import", { form })); reload(); imports.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const add = async () => {
    setErr(null);
    const body: any = { drama_type: f.drama_type, country: f.country };
    for (const k of ["title_ru", "title_en", "title_original"]) if (f[k]) body[k] = f[k];
    for (const k of ["year", "tmdb_id", "episode_count"]) if (f[k]) body[k] = Number(f[k]);
    try { await api("/api/v1/drama/dramas", { body }); setF(EMPTY); reload(); } catch (e) { setErr((e as Error).message); }
  };
  const verifyYear = async (d: any) => { await api(`/api/v1/drama/dramas/${d.id}`, { method: "PATCH", body: { year_verified: !d.year_verified } }); reload(); };

  return (
    <>
      <h1>{t("qd_catalog")}</h1>
      <div className="note">{t("qd_catalog_note")}</div>
      <div className="cols2">
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>{t("qd_import")}</h2>
          <input type="file" accept=".txt,.csv,.json" onChange={(e) => setFile(e.target.files?.[0] || null)} />
          <div className="form-grid" style={{ marginTop: 8 }}>
            <div><label>type</label><select value={dflt.drama_type} onChange={(e) => setDflt({ ...dflt, drama_type: e.target.value })}><option>long</option><option>short</option></select></div>
            <div><label>country</label><select value={dflt.country} onChange={(e) => setDflt({ ...dflt, country: e.target.value })}><option>CN</option><option>KR</option></select></div>
            <div><label>year (unverified)</label><input value={dflt.year} onChange={(e) => setDflt({ ...dflt, year: e.target.value })} /></div>
            <div><label>TXT title language</label><select value={dflt.title_field} onChange={(e) => setDflt({ ...dflt, title_field: e.target.value })}><option>title_ru</option><option>title_en</option><option>title_original</option></select></div>
          </div>
          <button className="primary" style={{ marginTop: 8 }} onClick={upload} disabled={!file}>{t("qd_import")}</button>
          {res && <div className="muted" style={{ marginTop: 8 }}>rows {res.total}: created {res.created}, updated {res.updated}, unchanged {res.unchanged}, errors {res.errors.length}
            {res.errors.map((e: any) => <div key={e.row} className="err">row {e.row}: {e.code} {e.error} {e.title}</div>)}</div>}
        </div>
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>{t("qd_manual")}</h2>
          <div className="form-grid">
            {["title_ru", "title_en", "title_original", "year", "tmdb_id", "episode_count"].map((k) => <div key={k}><label>{k}</label><input value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></div>)}
            <div><label>type</label><select value={f.drama_type} onChange={(e) => setF({ ...f, drama_type: e.target.value })}><option>long</option><option>short</option></select></div>
            <div><label>country</label><select value={f.country} onChange={(e) => setF({ ...f, country: e.target.value })}><option>CN</option><option>KR</option></select></div>
          </div>
          <button className="primary" style={{ marginTop: 8 }} onClick={add}>{t("add")}</button>
        </div>
      </div>
      <Err e={err || error} />
      <div className="row" style={{ marginBottom: 8 }}>
        <input placeholder="search" value={q} onChange={(e) => setQ(e.target.value)} />
        <select value={type} onChange={(e) => setType(e.target.value)}><option value="">all</option><option>long</option><option>short</option></select>
        <span className="muted">{data?.items?.length ?? 0} / {data?.total ?? 0}</span>
      </div>
      <table><thead><tr><th>title</th><th>type</th><th>country</th><th>year</th><th>TMDB</th><th>episodes</th><th>review</th><th>origin</th></tr></thead>
        <tbody>{data?.items?.map((d: any) => <tr key={d.id}>
          <td><a href={`/qdrama/${d.id}`}>{d.title_ru || d.title_en || d.title_original}</a><div className="muted">{[d.title_en, d.title_original].filter(Boolean).join(" · ")}</div></td>
          <td>{d.type}</td><td>{d.country}</td>
          <td>{d.year ?? "—"} <button onClick={() => verifyYear(d)} title="toggle verified">{d.year_verified ? "✓" : "?"}</button></td>
          <td>{d.tmdb_id ?? "—"}</td><td>{d.episode_count ?? "—"} <span className="muted">{d.episode_count_source}</span></td>
          <td>{d.needs_review ? <Badge v="pending" /> : ""}{d.review_notes?.map((n: any, i: number) => <div key={i} className="muted">{n.field}: {String(n.existing)} ≠ {String(n.import)}</div>)}</td>
          <td className="muted">{d.origin}</td></tr>)}</tbody></table>
      <h2>Imports</h2>
      <table><thead><tr><th>file</th><th>format</th><th>rows</th><th>created</th><th>updated</th><th>unchanged</th><th>errors</th><th>by</th></tr></thead>
        <tbody>{imports.data?.items?.map((j: any) => <tr key={j.id}><td>{j.filename}</td><td>{j.format}</td><td>{j.total}</td><td>{j.created}</td><td>{j.updated}</td><td>{j.unchanged}</td><td>{j.errors.length}</td><td className="muted">{j.created_by}</td></tr>)}</tbody></table>
    </>
  );
}
