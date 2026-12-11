"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const COMPONENTS = ["demand", "adaptation", "translation_gap", "catalog_fit", "feasibility"];

export default function Discovery() {
  const { t } = useT();
  const [status, setStatus] = useState("");
  const { data, error, reload } = useApi<any>(`/api/v1/discovery${status ? `?status=${status}` : ""}`);
  const [open, setOpen] = useState<string | null>(null);
  const { data: detail, reload: reloadDetail } = useApi<any>(open ? `/api/v1/discovery/${open}` : null);
  const [err, setErr] = useState<string | null>(null);
  const [csvRes, setCsvRes] = useState<any>(null);
  const [obs, setObs] = useState<any>({ language: "ru", found: "yes", url: "", site: "", observed_chapters: "", completeness: "", confidence: "low" });
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const review = (id: string, d: string) => run(async () => { await api(`/api/v1/discovery/${id}/${d}`, { body: {} }); reload(); if (open === id) reloadDetail(); });
  const v = (x: any) => (x === null || x === undefined ? <span className="muted">{t("unknown")}</span> : x);

  return (
    <>
      <h1>{t("discovery")}</h1>
      <div className="panel">
        <div className="muted" style={{ marginBottom: 8 }}>{t("discovery_note")}</div>
        <div className="row">
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">all</option>{["new", "approved", "hold", "rejected"].map((s) => <option key={s} value={s}>{s} ({data?.counts?.[s] ?? 0})</option>)}
          </select>
          <a href={`/api/v1/discovery/export.csv${status ? `?status=${status}` : ""}`}><button>{t("export_csv")}</button></a>
          <label>{t("import_csv")} <input type="file" accept=".csv" onChange={(e) => { const f = e.target.files?.[0]; if (!f) return; run(async () => { const fd = new FormData(); fd.append("file", f); setCsvRes(await api("/api/v1/discovery/import", { form: fd })); reload(); }); }} /></label>
          <button onClick={() => run(async () => { await api("/api/v1/discovery/rescore", { method: "POST" }); reload(); })}>↻ {t("score")}</button>
        </div>
        {data && <div className="muted">weights: {Object.entries(data.weights).map(([k, w]) => `${k} ${w}`).join(" · ")}</div>}
        {csvRes && <div>{csvRes.results.filter((r: any) => !r.ok).map((r: any) => <div key={r.row} className="err">row {r.row}: {r.error}</div>)}
          <span className="muted">{csvRes.results.filter((r: any) => r.ok).length}/{csvRes.results.length} rows ok</span></div>}
        <Err e={err || error} />
      </div>
      <table><thead><tr><th>{t("score")}</th><th>{t("coverage")}</th><th>{t("rights")}</th><th>title</th><th>author</th><th>{t("status")}</th><th>ch.</th><th>review</th><th>{t("actions")}</th></tr></thead>
        <tbody>{data?.items.map((c: any) => <tr key={c.id} style={open === c.id ? { background: "var(--panel)" } : undefined}>
          <td><b>{c.score ?? "—"}</b></td><td>{c.score_coverage != null ? `${Math.round(c.score_coverage * 100)}%` : "—"}</td>
          <td><Badge v={c.breakdown?.rights?.status ?? "unknown"} /></td>
          <td className="zh"><a onClick={() => setOpen(open === c.id ? null : c.id)} style={{ cursor: "pointer" }}>{c.title_zh}</a>{c.aliases?.length > 0 && <span className="muted"> ({c.aliases.join(", ")})</span>}</td>
          <td className="zh">{v(c.author_zh)}</td><td>{c.publication_status}</td><td>{v(c.chapter_count)}</td><td><Badge v={c.review_status} /></td>
          <td className="row">{["approve", "hold", "reject"].map((d) => <button key={d} onClick={() => review(c.id, d)}>{t(d)}</button>)}</td></tr>)}</tbody></table>

      {open && detail && <div className="panel" style={{ marginTop: 12 }}>
        <h2 className="zh">{detail.title_zh} {detail.author_zh && `· ${detail.author_zh}`}</h2>
        {detail.source_url && <div className="mono"><a href={detail.source_url} target="_blank" rel="noreferrer">{detail.source_url}</a></div>}
        <h3>{t("why_ranked")}</h3>
        <table><tbody>{COMPONENTS.map((k) => { const b = detail.breakdown?.[k] || {}; return <tr key={k}><td>{k}</td><td>w {b.weight}</td><td>{b.value != null ? b.value : <span className="muted">{t("unknown")}</span>}</td><td>{(b.evidence || []).map((e: string, i: number) => <div key={i} className="muted">{e}</div>)}</td></tr>; })}
          <tr><td>{t("rights")}</td><td colSpan={3}><Badge v={detail.breakdown?.rights?.status} /> {detail.breakdown?.rights?.detail}</td></tr></tbody></table>
        {detail.conflicts?.length > 0 && <><h3>conflicts</h3>{detail.conflicts.map((c: any, i: number) => <div key={i} className="err">{c.field}: kept {String(c.kept)} / seen {String(c.observed)} ({c.url || "—"}, {fmtDate(c.observed_at)})</div>)}</>}
        <h3>{t("dramas")}</h3>
        {detail.dramas.length === 0 ? <div className="muted">{t("unknown")}</div> : detail.dramas.map((d: any) => <div key={d.drama_id}><Badge v={d.match_status} /> {d.title_ru || d.title_en || d.title_zh} · {d.premiere_date || d.premiere_status} · {d.relationship}</div>)}
        <h3>{t("translations")}</h3>
        {detail.translations.map((o: any) => <div key={o.id}>{o.language.toUpperCase()}: {o.found === "none" ? "none found" : <a href={o.url} target="_blank" rel="noreferrer">{o.site || o.url}</a>} · {o.observed_chapters ?? "?"} ch · completeness {o.completeness ?? "?"} · {o.confidence} · {fmtDate(o.observed_at)}</div>)}
        <div className="row" style={{ marginTop: 8 }}>
          <select value={obs.language} onChange={(e) => setObs({ ...obs, language: e.target.value })}><option>ru</option><option>en</option></select>
          <select value={obs.found} onChange={(e) => setObs({ ...obs, found: e.target.value })}><option value="yes">found</option><option value="none">none found</option></select>
          <input placeholder="url" value={obs.url} onChange={(e) => setObs({ ...obs, url: e.target.value })} />
          <input placeholder="site" value={obs.site} onChange={(e) => setObs({ ...obs, site: e.target.value })} style={{ width: 100 }} />
          <input placeholder="chapters" value={obs.observed_chapters} onChange={(e) => setObs({ ...obs, observed_chapters: e.target.value })} style={{ width: 80 }} />
          <input placeholder="0..1" value={obs.completeness} onChange={(e) => setObs({ ...obs, completeness: e.target.value })} style={{ width: 60 }} />
          <select value={obs.confidence} onChange={(e) => setObs({ ...obs, confidence: e.target.value })}>{["low", "medium", "high"].map((x) => <option key={x}>{x}</option>)}</select>
          <button onClick={() => run(async () => {
            await api(`/api/v1/discovery/${open}/translations`, { body: { language: obs.language, found: obs.found, url: obs.url || null, site: obs.site || null, confidence: obs.confidence,
              observed_chapters: obs.observed_chapters ? Number(obs.observed_chapters) : null, completeness: obs.completeness ? Number(obs.completeness) : null } });
            reloadDetail(); reload();
          })}>{t("add_translation")}</button>
        </div>
      </div>}
    </>
  );
}
