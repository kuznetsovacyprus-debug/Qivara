"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

// Edition Studio: an extension of Illustration Studio for the Digital Collector's Edition / Immersive Reading.
type Run = (fn: () => Promise<unknown>, after?: () => void) => Promise<void>;
const pct = (v: number | null | undefined) => (v === null || v === undefined ? "—" : `${Math.round(v * 100)}%`);
const variant = (a: any, name: string) => (a?.media_ref_id && a?.variants?.[name] ? `/api/v1/edition/media/${a.media_ref_id}/variants/${name}` : null);

export default function EditionStudio() {
  const { t } = useT();
  const [err, setErr] = useState<string | null>(null);
  const [work, setWork] = useState<string>("");
  const { data: eds, reload } = useApi<any>("/api/v1/edition/editions");
  const run: Run = async (fn, after) => { setErr(null); try { await fn(); after?.(); reload(); } catch (e) { setErr((e as Error).message); } };
  return (
    <>
      <h1>{t("edition")}</h1>
      <Err e={err} />
      <Pilot run={run} />
      <table><thead><tr><th>{t("ed_cover")}</th><th>{t("il_novel")}</th><th>{t("ed_state")}</th><th>{t("ed_readiness")}</th><th>EN / RU</th>
        <th>{t("ed_design")}</th><th>{t("il_rights")}</th><th>visual / editorial</th><th>{t("ed_cost")}</th></tr></thead>
        <tbody>{eds?.editions?.length ? eds.editions.map((r: any) => (
          <tr key={r.edition_id} onClick={() => setWork(r.work_id)} style={{ cursor: "pointer", background: work === r.work_id ? "#eef2ff" : undefined }}>
            <td>{variant(r.cover, "thumb_webp") ? <img src={variant(r.cover, "thumb_webp")!} alt={r.cover.alt_ru || ""} style={{ width: 48, height: 72, objectFit: "cover" }} /> : "—"}</td>
            <td><div className="zh">{r.title_zh}</div><div className="muted">{r.title_ru || r.title_en || ""}{r.pilot ? " · pilot" : ""} · v{r.edition_version}</div></td>
            <td><Badge v={r.state} />{r.state_manual ? " ✎" : ""}</td>
            <td><b>{r.readiness_score ?? "—"}</b> <span className="muted">({pct(r.coverage)})</span></td>
            <td>{pct(r.translations?.en?.ready_ratio)} / {pct(r.translations?.ru?.ready_ratio)}</td>
            <td>{r.design ? <><Swatches p={r.design.palette} /> <Badge v={r.design.status} /></> : "—"}</td>
            <td><Badge v={r.rights_status === "cleared" ? "ok" : "error"} /> {r.rights_status}</td>
            <td>{r.visual_quality_score ?? "—"} / {r.editorial_quality_score ?? "—"}</td>
            <td>${r.production_cost.toFixed(4)}</td>
          </tr>)) : <tr><td colSpan={9} className="muted">{t("ed_no_edition")}</td></tr>}</tbody></table>
      {work && <Work key={work} work={work} run={run} />}
      <SettingsPanel run={run} />
      <Templates />
    </>
  );
}

function Swatches({ p }: { p: any }) {
  if (!p) return null;
  return <span>{["primary", "secondary", "accent"].map((k) => p[k] && <span key={k} title={`${k} ${p[k]}`} style={{ display: "inline-block", width: 14, height: 14, borderRadius: 3, background: p[k], marginRight: 2, border: "1px solid #ccc" }} />)}</span>;
}

function Pilot({ run }: { run: Run }) {
  const { t } = useT();
  const { data, reload } = useApi<any>("/api/v1/edition/pilot");
  const [sel, setSel] = useState<string[]>([]);
  if (!data) return null;
  const toggle = (id: string) => setSel((s) => (s.includes(id) ? s.filter((x) => x !== id) : [...s, id].slice(0, data.size)));
  return (
    <details className="panel" open={!data.pilot.length}><summary><b>{t("ed_pilot")}</b> · {t("ed_bulk")}: {data.bulk_enabled ? "on" : "off"}</summary>
      <table><tbody>{data.candidates.map((c: any) => <tr key={c.work_id}>
        <td><input type="checkbox" disabled={!c.eligible} checked={sel.includes(c.work_id)} onChange={() => toggle(c.work_id)} /></td>
        <td className="zh">{c.title_zh}</td><td>priority {c.priority ?? "—"}</td><td>{c.chapters_with_text} ch.</td></tr>)}</tbody></table>
      <button className="primary" onClick={() => run(() => api("/api/v1/edition/pilot/start", { method: "POST", body: { work_ids: sel.length ? sel : null } }), reload)}>{t("ed_start_pilot")}</button>
      {data.pilot.length > 0 && <table><thead><tr><th>{t("il_novel")}</th><th>{t("ed_state")}</th><th>{t("ed_readiness")}</th><th>{t("il_rights")}</th><th>design</th><th>$ / ch.</th></tr></thead>
        <tbody>{data.pilot.map((p: any) => <tr key={p.edition_id}><td className="zh">{p.title_zh}</td><td><Badge v={p.state} /></td><td>{p.readiness ?? "—"} ({pct(p.coverage)})</td>
          <td>{p.rights}</td><td>{p.design_status} {p.readability_ok ? "✓" : "✕"}</td><td>{p.cost_per_chapter ?? "—"}</td></tr>)}</tbody></table>}
    </details>
  );
}

function Work({ work, run }: { work: string; run: Run }) {
  const { t } = useT();
  const { data: d, reload } = useApi<any>(`/api/v1/edition/works/${work}`);
  const { data: st } = useApi<any>("/api/v1/edition/settings");
  const [tab, setTab] = useState("ed_preview");
  if (!d) return null;
  const r = (fn: () => Promise<unknown>) => run(fn, reload);
  return (
    <div className="panel">
      <div className="row">
        <h2 className="zh" style={{ margin: 0 }}>{d.title_zh}</h2>
        <button className="primary" onClick={() => r(() => api(`/api/v1/edition/works/${work}/build`, { method: "POST" }))}>{t("ed_build")}</button>
        {t("ed_state")} <select value={d.state_manual ? d.state : ""} onChange={(e) => r(() => api(`/api/v1/edition/works/${work}/state`, { method: "PUT", body: { state: e.target.value || null } }))}>
          <option value="">{t("ed_auto")} ({d.state})</option>{st?.states?.map((s: string) => <option key={s}>{s}</option>)}</select>
        <span className="muted">drama: {d.has_confirmed_adaptation ? "confirmed" : "—"} · {d.publication_status}</span>
      </div>
      <Readiness d={d} />
      <div className="row" style={{ marginTop: 8 }}>{["ed_preview", "ed_design", "ed_cover", "ed_chapters", "ed_quotes", "ed_collections", "ed_reading"].map((k) =>
        <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>{t(k)}</button>)}</div>
      {tab === "ed_preview" && <Previews work={work} d={d} />}
      {tab === "ed_design" && <Design work={work} d={d} r={r} />}
      {tab === "ed_cover" && <Assets work={work} d={d} r={r} />}
      {tab === "ed_chapters" && <Chapters work={work} />}
      {tab === "ed_quotes" && <Quotes work={work} r={r} />}
      {tab === "ed_collections" && <Collections work={work} />}
      {tab === "ed_reading" && <Reading work={work} d={d} r={r} />}
    </div>
  );
}

function Readiness({ d }: { d: any }) {
  const { t } = useT();
  const rd = d.readiness || {};
  return (
    <div style={{ marginTop: 8 }}>
      <b>{t("ed_readiness")}: {d.readiness_score ?? "—"}</b> <span className="muted">({pct(rd.coverage)} of weights known)</span>
      <table><tbody>{Object.entries(rd.components || {}).map(([k, v]: any) => <tr key={k}><td>{k}</td><td>{rd.weights?.[k]}</td><td>{pct(v.value)}</td><td className="muted">{v.basis}</td></tr>)}</tbody></table>
      <div className={d.rights_status === "cleared" ? "muted" : "err"}>{t("ed_rights_gate")} {d.rights_status}{d.rights_blockers?.length ? ": " + d.rights_blockers.join("; ") : ""}</div>
    </div>
  );
}

function Design({ work, d, r }: { work: string; d: any; r: (fn: () => Promise<unknown>) => void }) {
  const { t } = useT();
  const { data: tp } = useApi<any>("/api/v1/edition/templates");
  const ds = d.design_system;
  const [tk, setTk] = useState<string>(ds?.template_key || "");
  const [json, setJson] = useState<string>("");
  return (<div>
    <div className="row">
      <select value={tk} onChange={(e) => setTk(e.target.value)}><option value="">auto</option>{tp?.templates?.map((x: any) => <option key={x.key} value={x.key}>{x.name}</option>)}</select>
      <button onClick={() => r(() => api(`/api/v1/edition/works/${work}/design/build`, { method: "POST", body: { template_key: tk || null, use_ai: true } }))}>{t("ed_build_design")}</button>
      <button onClick={() => r(() => api(`/api/v1/edition/works/${work}/design/build`, { method: "POST", body: { template_key: tk || null, use_ai: false } }))}>{t("ed_template_only")}</button>
      {ds && <button className="primary" disabled={!ds.readability?.ok} onClick={() => r(() => api(`/api/v1/edition/works/${work}/design/approve`, { method: "POST" }))}>{t("il_approve")}</button>}
    </div>
    {ds && <>
      <p>{ds.template_key} · v{ds.version} · <Badge v={ds.status} /> · {ds.origin} {ds.approved_by ? `· ${ds.approved_by}` : ""}</p>
      <p><i>{ds.design.concept}</i></p>
      <table><thead><tr><th>theme</th><th>primary</th><th>secondary</th><th>accent</th></tr></thead><tbody>
        {Object.entries(ds.design.palette.on_theme || {}).map(([th, cols]: any) => <tr key={th}><td>{th}</td>
          {["primary", "secondary", "accent"].map((k) => <td key={k} style={{ background: ds.design.palette.themes[th].bg, color: cols[k], fontWeight: 600 }}>{cols[k]}</td>)}</tr>)}</tbody></table>
      <details><summary>readability {ds.readability?.ok ? "✓" : "✕"}</summary>
        <table><tbody>{ds.readability?.checks?.map((c: any) => <tr key={c.check}><td>{c.check}</td><td>{String(c.value)}</td><td>{c.ok ? "✓" : "✕"}{c.adjusted ? " (adjusted for theme)" : ""}</td></tr>)}</tbody></table></details>
      <details><summary>JSON</summary>
        <textarea rows={14} defaultValue={JSON.stringify(ds.design, null, 1)} onChange={(e) => setJson(e.target.value)} />
        <button onClick={() => r(() => api(`/api/v1/edition/works/${work}/design`, { method: "PUT", body: JSON.parse(json || "{}") }))}>{t("save")}</button></details>
    </>}
  </div>);
}

function Assets({ work, d, r }: { work: string; d: any; r: (fn: () => Promise<unknown>) => void }) {
  const { t } = useT();
  const [role, setRole] = useState("cover");
  const { data } = useApi<any>(`/api/v1/edition/works/${work}/assets/candidates?role=${role}`);
  const [alt, setAlt] = useState({ en: "", ru: "" });
  return (<div>
    <div className="row">
      <select value={role} onChange={(e) => setRole(e.target.value)}>{["cover", "banner"].map((x) => <option key={x}>{x}</option>)}</select>
      alt EN <input value={alt.en} onChange={(e) => setAlt({ ...alt, en: e.target.value })} /> alt RU <input value={alt.ru} onChange={(e) => setAlt({ ...alt, ru: e.target.value })} />
    </div>
    <h2>{t("ed_cover")} / {t("ed_banner")}</h2>
    {d.assets.map((a: any) => <div key={a.id} style={{ display: "inline-block", margin: 6 }}>
      {variant(a, "mobile_webp") && <img src={variant(a, "mobile_webp")!} alt={a.alt_ru || ""} style={{ height: 140 }} />}
      <div>{a.role} · <Badge v={a.status} /> · {a.attribution}</div>
      {a.status !== "approved" && <button onClick={() => r(() => api(`/api/v1/edition/assets/${a.id}/approve`, { method: "POST", body: {} }))}>{t("il_approve")}</button>}
      <button className="danger" onClick={() => r(() => api(`/api/v1/edition/assets/${a.id}/reject`, { method: "POST" }))}>✕</button>
    </div>)}
    <h2>{t("ed_candidates")}</h2>
    {data?.candidates?.map((c: any) => <div key={c.media_ref_id} style={{ display: "inline-block", width: 180, margin: 4, verticalAlign: "top" }}>
      {c.image?.preview && <img src={c.image.preview} alt="" style={{ width: 180, height: 110, objectFit: "cover" }} />}
      <div className="muted">{c.origin} · {c.kind} · {c.score}</div>
      <button onClick={() => r(() => api(`/api/v1/edition/works/${work}/assets`, { method: "POST", body: { role, media_ref_id: c.media_ref_id, alt_en: alt.en || null, alt_ru: alt.ru || null } }))}>{t("ed_choose")}</button>
    </div>)}
  </div>);
}

function Chapters({ work }: { work: string }) {
  const { data } = useApi<any>(`/api/v1/edition/works/${work}/chapters`);
  return <table><thead><tr><th>#</th><th>title</th><th>EN</th><th>RU</th><th>pkg</th><th>img</th><th>sep</th><th>quotes</th><th>banner</th></tr></thead>
    <tbody>{data?.chapters?.map((c: any) => <tr key={c.chapter_id}><td>{c.sequence}</td><td className="zh">{c.title_zh}</td>
      <td>{c.readiness?.locales?.en?.ready ? "✓" : c.readiness?.locales?.en?.status || "—"}</td><td>{c.readiness?.locales?.ru?.ready ? "✓" : c.readiness?.locales?.ru?.status || "—"}</td>
      <td>v{c.package_version}</td><td>{c.images}</td><td>{c.separators}</td><td>{c.quotes}</td><td>{c.banner ? "✓" : ""}</td></tr>)}</tbody></table>;
}

function Quotes({ work, r }: { work: string; r: (fn: () => Promise<unknown>) => void }) {
  const { t } = useT();
  const { data, reload } = useApi<any>(`/api/v1/edition/works/${work}/quotes`);
  const act = (id: string, a: string) => r(async () => { await api(`/api/v1/edition/quotes/${id}/${a}`, { method: "POST", body: {} }); reload(); });
  return <table><tbody>{data?.quotes?.map((q: any) => <tr key={q.quote_id}><td>{q.sequence}</td><td>{q.category}</td>
    <td>{q.text_ru || <span className="muted">—</span>}<div className="muted">{q.text_en}</div><div className="muted">{q.reason}</div></td>
    <td><Badge v={q.status} /></td><td><button onClick={() => act(q.quote_id, "approve")}>{t("il_approve")}</button><button className="danger" onClick={() => act(q.quote_id, "reject")}>✕</button></td></tr>)}</tbody></table>;
}

function Collections({ work }: { work: string }) {
  const [through, setThrough] = useState<string>("");
  const { data } = useApi<any>(`/api/v1/edition/works/${work}/collections${through ? `?through=${through}` : ""}`);
  return (<div>
    <div className="row">reader at chapter <input style={{ width: 70 }} value={through} onChange={(e) => setThrough(e.target.value)} placeholder="all" /></div>
    <h2>characters ({data?.characters?.length ?? 0})</h2>
    <table><tbody>{data?.characters?.map((c: any) => <tr key={c.character_id}><td className="zh">{c.name_zh}</td><td>{c.name_ru || ""} / {c.name_en || ""}</td>
      <td>ch. {c.spoiler_unlock_chapter}</td><td className="muted">{c.facets.map((f: any) => `${f.predicate}: ${f.value ?? ""}`).join("; ")}</td><td>{c.actor || ""}</td></tr>)}</tbody></table>
    <h2>world ({data?.world?.length ?? 0})</h2>
    <table><tbody>{data?.world?.map((w: any) => <tr key={w.entity_id}><td className="zh">{w.name_zh}</td><td>{w.kind}</td><td>ch. {w.spoiler_unlock_chapter}</td><td>{w.images.length} img</td></tr>)}</tbody></table>
    <h2>relationships ({data?.relationships?.edges?.length ?? 0})</h2>
    <table><tbody>{data?.relationships?.edges?.map((e: any, i: number) => <tr key={i}><td>{e.type}</td><td className="muted">{e.history.map((h: any) => `${h.state}@${h.chapter}`).join(" → ")}</td></tr>)}</tbody></table>
  </div>);
}

function Reading({ work, d, r }: { work: string; d: any; r: (fn: () => Promise<unknown>) => void }) {
  const c = d.reading_config || {};
  const put = (body: any) => r(() => api(`/api/v1/edition/works/${work}/reading`, { method: "PUT", body }));
  return (<div className="row">
    mode <select value={c.default_mode} onChange={(e) => put({ default_mode: e.target.value })}>{c.modes?.map((m: string) => <option key={m}>{m}</option>)}</select>
    theme <select value={c.default_theme} onChange={(e) => put({ default_theme: e.target.value })}>{c.themes?.map((m: string) => <option key={m}>{m}</option>)}</select>
    <label><input type="checkbox" checked={!!c.allow_hide_illustrations} onChange={(e) => put({ allow_hide_illustrations: e.target.checked })} /> hide illustrations</label>
    <label><input type="checkbox" checked={!!c.allow_hide_decorations} onChange={(e) => put({ allow_hide_decorations: e.target.checked })} /> hide decorations</label>
    <span className="muted">music: {c.music?.enabled ? "on" : "off (licensed metadata only)"}</span>
  </div>);
}

// Previews: novel card, novel page, chapter, character card and world entry, mobile and desktop, in each theme.
function Previews({ work, d }: { work: string; d: any }) {
  const { t } = useT();
  const [theme, setTheme] = useState("light");
  const { data: ch } = useApi<any>(`/api/v1/edition/works/${work}/chapters`);
  const first = ch?.chapters?.find((c: any) => c.package_version > 0) || ch?.chapters?.[0];
  const { data: pkg } = useApi<any>(first ? `/api/v1/edition/chapters/${first.chapter_id}/presentation` : null);
  const { data: col } = useApi<any>(`/api/v1/edition/works/${work}/collections?through=${first?.sequence ?? 1}`);
  const ds = d.design_system?.design;
  if (!ds) return <p className="muted">{t("ed_design")}: —</p>;
  const th = ds.palette.themes[theme];
  const on = ds.palette.on_theme?.[theme] || ds.palette;
  const typo = ds.typography;
  const cover = d.assets.find((a: any) => a.role === "cover" && a.status !== "rejected");
  const surface = (w: number, children: React.ReactNode) => (
    <div style={{ width: w, background: th.bg, color: th.text, fontFamily: `${typo.body_family}, serif`, fontSize: typo.body_size_px * (w < 500 ? 0.9 : 1),
      lineHeight: typo.line_height, padding: 16, border: "1px solid #ccc", borderRadius: 8, display: "inline-block", verticalAlign: "top", margin: 6 }}>{children}</div>);
  const title = (s: string) => <div style={{ fontFamily: `${typo.heading_family}, serif`, color: on.primary, fontSize: "1.4em", fontWeight: 600 }}>{s}</div>;
  const views: [string, (w: number) => React.ReactNode][] = [
    ["card", (w) => <div style={{ display: "flex", gap: 10 }}>{variant(cover, "thumb_webp") ? <img src={variant(cover, "thumb_webp")!} alt={cover.alt_ru || ""} style={{ width: w < 500 ? 70 : 100, aspectRatio: "2/3", objectFit: "cover" }} /> : <div style={{ width: 70, aspectRatio: "2/3", background: on.secondary }} />}
      <div>{title(d.title_ru || d.title_zh)}<div style={{ color: on.accent }}>{d.state}</div></div></div>],
    ["novel", (w) => <>{variant(cover, w < 500 ? "mobile_webp" : "desktop_webp") && <img src={variant(cover, w < 500 ? "mobile_webp" : "desktop_webp")!} alt={cover.alt_ru || ""} style={{ width: "100%", maxHeight: 220, objectFit: "cover" }} />}
      {title(d.title_ru || d.title_zh)}<div style={{ borderTop: `2px solid ${on.accent}`, margin: "8px 0" }} /><i>{ds.concept}</i></>],
    ["chapter", () => <>{title(`${first?.sequence ?? ""}. ${pkg?.package?.title_zh ?? ""}`)}
      {[0, 1, 2].map((i) => <div key={i} style={{ maxWidth: `${typo.measure_ch}ch`, height: "0.6em", margin: "0.5em 0", background: th.text, opacity: 0.15, borderRadius: 3 }} />)}
      {(pkg?.package?.placements || []).slice(0, 1).map((p: any) => <div key={p.scene_id || p.after_segment_id} style={{ color: on.secondary, fontSize: "0.8em" }}>[image after {p.after_segment_id}] {p.alt_ru}</div>)}
      <div style={{ textAlign: "center", color: on.accent }}>{ds.separator} ✦</div>
      {(pkg?.package?.quotes || []).slice(0, 1).map((q: any) => <blockquote key={q.quote_id} style={{ borderLeft: `3px solid ${on.accent}`, paddingLeft: 10 }}>{q.text_ru}</blockquote>)}</>],
    ["character", () => { const c = col?.characters?.[0]; return c ? <>{title(c.name_ru || c.name_zh)}<div className="zh">{c.name_zh}</div><div style={{ color: on.accent }}>ch. {c.first_appearance_chapter}</div>
      <div style={{ fontSize: "0.85em" }}>{c.facets.slice(0, 3).map((f: any) => `${f.predicate}: ${f.value ?? ""}`).join(" · ")}</div></> : "—"; }],
    ["world", () => { const w = col?.world?.[0]; return w ? <>{title(w.name_ru || w.name_zh)}<div style={{ color: on.accent }}>{w.kind}</div><div style={{ fontSize: "0.85em" }}>{w.facts.length} facts</div></> : "—"; }],
  ];
  return (<div>
    <div className="row">{Object.keys(ds.palette.themes).map((k) => <button key={k} className={k === theme ? "primary" : ""} onClick={() => setTheme(k)}>{k}</button>)}</div>
    {views.map(([name, render]) => <div key={name}><h2>{name}</h2>{surface(360, render(360))}{surface(720, render(720))}</div>)}
  </div>);
}

function SettingsPanel({ run }: { run: Run }) {
  const { t } = useT();
  const { data, reload } = useApi<any>("/api/v1/edition/settings");
  if (!data) return null;
  const s = data.settings;
  const w = { ...data.default_weights, ...(s.edition_readiness_weights || {}) };
  const put = (body: any) => run(() => api("/api/v1/edition/settings", { method: "PUT", body }), reload);
  return (<details className="panel"><summary>{t("ed_weights")} · {t("ed_threshold")} {s.edition_complete_threshold}</summary>
    <div className="row">{Object.entries(w).map(([k, v]: any) => <label key={k}>{k} <input style={{ width: 50 }} defaultValue={v}
      onBlur={(e) => put({ edition_readiness_weights: { ...(s.edition_readiness_weights || {}), [k]: Number(e.target.value) } })} /></label>)}</div>
    <div className="row">{t("ed_threshold")} <input style={{ width: 60 }} defaultValue={s.edition_complete_threshold} onBlur={(e) => put({ edition_complete_threshold: Number(e.target.value) })} />
      <label><input type="checkbox" checked={!!s.edition_bulk_enabled} onChange={(e) => put({ edition_bulk_enabled: e.target.checked })} /> {t("ed_bulk")}</label></div>
  </details>);
}

function Templates() {
  const { t } = useT();
  const { data } = useApi<any>("/api/v1/edition/templates");
  return (<details className="panel"><summary>{t("ed_templates")} ({data?.templates?.length ?? 0})</summary>
    <table><tbody>{data?.templates?.map((x: any) => <tr key={x.key}><td>{x.name}</td><td><Swatches p={x.base.palette} /></td><td className="muted">{x.base.concept}</td>
      <td className="muted">{x.genre_tags.join(", ")}</td><td>v{x.version} {x.origin}</td></tr>)}</tbody></table>
  </details>);
}
