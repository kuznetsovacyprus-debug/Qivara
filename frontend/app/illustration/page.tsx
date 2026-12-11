"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const TABS = ["il_media", "il_discovery", "il_characters", "il_locations", "il_planner", "il_matching", "il_genq",
  "il_review", "il_approved", "il_rejected", "il_rights", "il_costs", "il_failed"] as const;
const SLOT_TAB: Record<string, string> = { il_genq: "needs_generation", il_review: "pending_review", il_approved: "approved", il_rejected: "rejected" };

function Img({ m }: { m: any }) {
  if (!m) return <span className="muted">—</span>;
  return (
    <div style={{ display: "inline-block", width: 180, margin: 4, verticalAlign: "top" }}>
      {m.preview ? <img src={m.preview} alt={m.caption || ""} style={{ width: 180, height: 110, objectFit: "cover" }} /> : <div className="muted" style={{ height: 110 }}>{m.origin} · {m.media_asset_id}</div>}
      <div className="muted" style={{ fontSize: 12 }}>{m.kind} · <Badge v={m.lifecycle} /> · {m.rights_ok ? "✓ rights" : "✕ " + m.rights_reason}</div>
      {m.caption && <div style={{ fontSize: 12 }} className="zh">{m.caption}</div>}
    </div>
  );
}

export default function IllustrationStudio() {
  const { t } = useT();
  const [tab, setTab] = useState<string>("il_review");
  const [nid, setNid] = useState<string>("");
  const [err, setErr] = useState<string | null>(null);
  const { data: ov, reload: reloadOv } = useApi<any>("/api/v1/illustration/overview");
  const q = nid ? `novel_id=${nid}` : "";
  const run = async (fn: () => Promise<unknown>, after?: () => void) => { setErr(null); try { await fn(); after?.(); reloadOv(); } catch (e) { setErr((e as Error).message); } };
  return (
    <>
      <h1>{t("illustration")}</h1>
      <div className="row">
        <select value={nid} onChange={(e) => setNid(e.target.value)}>
          <option value="">{t("all")}</option>
          {ov?.items?.map((n: any) => <option key={n.novel_id} value={n.novel_id}>{n.title_zh}</option>)}
        </select>
        <button onClick={() => run(() => api("/api/v1/illustration/tick", { method: "POST" }))}>{t("il_tick")}</button>
        <Link href="/edition">{t("edition")} →</Link>
      </div>
      <table><thead><tr><th>{t("il_novel")}</th><th>{t("il_mode")}</th><th>{t("il_frequency")}</th><th>images</th><th>places</th><th>$</th></tr></thead>
        <tbody>{ov?.items?.map((n: any) => <tr key={n.novel_id} onClick={() => setNid(n.novel_id)} style={{ cursor: "pointer" }}>
          <td className="zh">{n.title_zh}</td><td><Badge v={n.mode} /></td><td>{n.frequency}</td>
          <td>{n.images_analyzed}/{n.images_found}</td><td className="muted">{Object.entries(n.slots).map(([k, v]) => `${k} ${v}`).join(" · ")}</td>
          <td>{n.spent.toFixed(4)} / {n.budget_usd}</td></tr>)}</tbody></table>
      {nid && <NovelPanel nid={nid} run={run} />}
      <div className="row" style={{ flexWrap: "wrap", marginTop: 12 }}>
        {TABS.map((k) => <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>{t(k)}</button>)}
      </div>
      <Err e={err} />
      {tab === "il_media" && <Media q={q} />}
      {tab === "il_discovery" && <Discovery q={q} nid={nid} run={run} />}
      {tab === "il_characters" && (nid ? <Characters nid={nid} run={run} /> : <p className="muted">{t("il_novel")}?</p>)}
      {tab === "il_locations" && (nid ? <Locations nid={nid} /> : <p className="muted">{t("il_novel")}?</p>)}
      {(tab === "il_planner" || tab === "il_matching") && (nid ? <Chapters nid={nid} run={run} /> : <p className="muted">{t("il_novel")}?</p>)}
      {SLOT_TAB[tab] && <Slots status={SLOT_TAB[tab]} q={q} run={run} />}
      {tab === "il_rights" && <Rights />}
      {tab === "il_costs" && <Costs />}
      {tab === "il_failed" && <Failed />}
    </>
  );
}

function NovelPanel({ nid, run }: { nid: string; run: any }) {
  const { t } = useT();
  const { data: d, reload } = useApi<any>(`/api/v1/illustration/novels/${nid}`);
  const { data: st } = useApi<any>("/api/v1/illustration/settings");
  const [style, setStyle] = useState<string>("");
  if (!d) return null;
  const p = d.profile;
  const put = (body: any) => run(() => api(`/api/v1/illustration/novels/${nid}/profile`, { method: "PUT", body }), reload);
  return (
    <div className="panel">
      <div className="row">
        {t("il_mode")} <select value={p.mode} onChange={(e) => put({ mode: e.target.value })}>{st?.modes?.map((m: string) => <option key={m}>{m}</option>)}</select>
        {t("il_frequency")} <select value={p.frequency} onChange={(e) => put({ frequency: e.target.value })}>{st?.frequencies?.map((m: string) => <option key={m}>{m}</option>)}</select>
        {t("il_budget")} <input style={{ width: 80 }} defaultValue={p.budget_usd} onBlur={(e) => put({ budget_usd: Number(e.target.value) })} />
        max/ch <input style={{ width: 50 }} defaultValue={p.max_per_chapter} onBlur={(e) => put({ max_per_chapter: Number(e.target.value) })} />
      </div>
      <div className="muted">{t("il_estimate")}: {Object.entries(d.estimate.parts).map(([k, v]: any) => `${k}: ${v.total ?? v.upper_bound ?? "?"} (${v.basis || v.places_basis || v.note || ""})`).join(" | ")}</div>
      <div className="muted">{t("il_costs")}: found {d.costs.images_found} · analysed {d.costs.images_analyzed} · stills used {d.costs.stills_used} · AI {d.costs.ai_generations} · total ${d.costs.total.toFixed(4)} · left ${d.costs.budget_left.toFixed(4)}</div>
      <details><summary>{t("il_style")} v{p.style_bible_version}</summary>
        <textarea rows={10} style={{ width: "100%" }} defaultValue={JSON.stringify(p.style_bible, null, 1)} onChange={(e) => setStyle(e.target.value)} />
        <div className="row">
          <button onClick={() => run(() => api(`/api/v1/illustration/novels/${nid}/style-bible`, { method: "PUT", body: JSON.parse(style || "{}") }), reload)}>{t("save")}</button>
          <button onClick={() => run(() => api(`/api/v1/illustration/novels/${nid}/style-bible/build`, { method: "POST" }), reload)}>{t("il_build_style")}</button>
        </div>
      </details>
    </div>
  );
}

function Media({ q }: { q: string }) {
  const [life, setLife] = useState("");
  const { data } = useApi<any>(`/api/v1/illustration/media?${q}&lifecycle=${life}&limit=200`);
  return (<>
    <select value={life} onChange={(e) => setLife(e.target.value)}>{["", "discovered", "analyzed", "matched", "approved", "published", "rejected"].map((x) => <option key={x} value={x}>{x || "—"}</option>)}</select>
    <span className="muted"> {data?.total}</span>
    <div>{data?.items?.map((m: any) => <Img key={m.id} m={m} />)}</div>
  </>);
}

function Discovery({ q, nid, run }: { q: string; nid: string; run: any }) {
  const { t } = useT();
  const { data, reload } = useApi<any>(`/api/v1/illustration/searches?${q}`);
  const { data: src } = useApi<any>("/api/v1/illustration/sources");
  const [url, setUrl] = useState("");
  const [file, setFile] = useState<File | null>(null);
  return (<>
    {nid && <div className="panel row">
      <button onClick={() => run(() => api(`/api/v1/illustration/novels/${nid}/discovery?force=true`, { method: "POST" }), reload)}>Drama Visual Discovery</button>
      <input placeholder={t("il_gallery")} value={url} onChange={(e) => setUrl(e.target.value)} />
      <button onClick={() => run(() => api(`/api/v1/illustration/novels/${nid}/media/official-gallery`, { method: "POST", body: { page_url: url } }), reload)}>OK</button>
      <input type="file" accept="image/*" onChange={(e) => setFile(e.target.files?.[0] || null)} />
      <button disabled={!file} onClick={() => run(() => { const f = new FormData(); f.append("file", file as File); return api(`/api/v1/illustration/novels/${nid}/media/upload`, { method: "POST", form: f }); }, reload)}>{t("il_upload")}</button>
    </div>}
    <table><tbody>{data?.items?.map((r: any) => <tr key={r.id}><td>{r.created_at.slice(0, 16)}</td><td>{r.adapter}</td><td>{r.purpose}</td><td><Badge v={r.status} /></td>
      <td>{r.found}/{r.new_assets}</td><td className="zh muted">{r.queries.slice(0, 4).join(" · ")}{r.queries.length > 4 ? " …" : ""}</td><td className="muted">{r.error}</td></tr>)}</tbody></table>
    <h3>{t("il_sources")}</h3>
    <table><tbody>{src?.items?.map((s: any) => <tr key={s.key}><td>{s.label}</td><td><Badge v={s.availability} /></td><td>{s.usable ? "✓" : "—"}</td><td>{s.priority}</td><td>{s.daily_limit}/day</td><td className="muted">{s.note}</td></tr>)}</tbody></table>
  </>);
}

function Characters({ nid, run }: { nid: string; run: any }) {
  const { data, reload } = useApi<any>(`/api/v1/illustration/novels/${nid}/characters`);
  return (<table><tbody>{data?.items?.map((c: any) => <tr key={c.entity_id}>
    <td className="zh">{c.name_zh}</td><td>{c.pinyin}</td><td>ch. {c.first_appearance_chapter}</td>
    <td className="zh"><input defaultValue={c.drama_character_zh || ""} placeholder="drama character" onBlur={(e) => run(() => api(`/api/v1/illustration/characters/${c.entity_id}`, { method: "PUT", body: { drama_character_zh: e.target.value || null } }), reload)} /></td>
    <td>{c.actor}</td>
    <td><textarea rows={2} defaultValue={c.consistency_prompt || ""} onBlur={(e) => run(() => api(`/api/v1/illustration/characters/${c.entity_id}`, { method: "PUT", body: { consistency_prompt: e.target.value } }), reload)} /></td>
    <td>{c.portraits.map((m: any) => <Img key={m.id} m={m} />)}</td></tr>)}</tbody></table>);
}

function Locations({ nid }: { nid: string }) {
  const { data } = useApi<any>(`/api/v1/illustration/novels/${nid}/locations`);
  return (<>{data?.items?.map((l: any) => <div key={l.entity_id} className="panel"><b className="zh">{l.name_zh}</b> <span className="muted">ch. {l.first_sequence}</span>
    <div>{l.images.map((m: any) => <Img key={m.id} m={m} />)}</div></div>)}
    <div>{data?.unassigned_images?.map((m: any) => <Img key={m.id} m={m} />)}</div></>);
}

function Chapters({ nid, run }: { nid: string; run: any }) {
  const { t } = useT();
  const { data, reload } = useApi<any>(`/api/v1/illustration/novels/${nid}/chapters`);
  return (<table><tbody>{data?.items?.map((c: any) => <tr key={c.chapter_id}>
    <td>{c.sequence}</td><td className="zh"><Link href={`/illustration/chapters/${c.chapter_id}`}>{c.title_zh}</Link></td>
    <td className="muted">{Object.entries(c.slots).map(([k, v]) => `${k} ${v}`).join(" · ") || "—"}</td>
    <td>{c.has_text && <button onClick={() => run(() => api(`/api/v1/illustration/chapters/${c.chapter_id}/plan`, { method: "POST" }), reload)}>{t("il_plan")}</button>}</td></tr>)}</tbody></table>);
}

function SlotRow({ s, run, reload }: { s: any; run: any; reload: () => void }) {
  const { t } = useT();
  const act = (a: string, body?: any) => run(() => api(`/api/v1/illustration/slots/${s.id}/${a}`, { method: "POST", body }), reload);
  return (<tr>
    <td>ch. {s.sequence}<br /><span className="muted">{s.after_block_id}</span></td>
    <td className="zh">{s.event_zh}<div className="muted">{s.scene?.visual_zh}</div><div className="muted">{s.alt_ru}</div></td>
    <td><Img m={s.image} /></td>
    <td>{s.match_type ? t(s.match_type === "exact_scene" ? "il_exact" : "il_atmo") : "—"}<br />{s.match_score != null ? Math.round(s.match_score * 100) + "%" : ""}{s.manual ? " (manual)" : ""}</td>
    <td><Badge v={s.status} /><div className="muted">{s.error || s.reject_reason}</div>{s.best_blocked_by_rights && <div className="muted">best blocked: {s.best_blocked_by_rights.rights_reason}</div>}</td>
    <td>
      {s.status === "pending_review" && <button onClick={() => act("approve")}>{t("il_approve")}</button>}
      {s.image && <button onClick={() => act("reject", { reason: prompt("reason?") || "" })}>{t("il_reject")}</button>}
      <button onClick={() => act("rematch")}>{t("il_rematch")}</button>
      <button onClick={() => act("research")}>{t("il_research")}</button>
      <button onClick={() => act("generate")}>{t("il_generate")}</button>
      <button onClick={() => { const id = prompt("media id"); if (id) act("replace", { media_ref_id: id }); }}>{t("il_replace")}</button>
    </td></tr>);
}

function Slots({ status, q, run }: { status: string; q: string; run: any }) {
  const { data, reload } = useApi<any>(`/api/v1/illustration/slots?status=${status}&${q}`);
  return <table><tbody>{data?.items?.map((s: any) => <SlotRow key={s.id} s={s} run={run} reload={reload} />)}</tbody></table>;
}

function Rights() {
  const { t } = useT();
  const { data } = useApi<any>("/api/v1/illustration/rights");
  return (<><p className="muted">{t("il_rights_note")}</p><div>{JSON.stringify(data?.by_status)}</div>
    <table><tbody>{data?.blocked_places?.map((b: any) => <tr key={b.slot.id}><td>ch. {b.slot.sequence}</td><td className="zh">{b.slot.event_zh}</td><td><Img m={b.image} /></td>
      <td>{b.image && <Link href={`#`} onClick={async (e) => { e.preventDefault(); const st = prompt("rights status: cleared|restricted|denied", "cleared"); if (st) await api(`/api/v1/illustration/media/${b.image.id}/rights`, { method: "PUT", body: { status: st, allowed_uses: st === "cleared" ? ["web_reading"] : [], holder: prompt("holder") || null } }); }}>rights…</Link>}</td></tr>)}</tbody></table></>);
}

function Costs() {
  const { data } = useApi<any>("/api/v1/illustration/costs");
  return (<>
    <table><thead><tr><th></th><th>found</th><th>analysed</th><th>stills</th><th>AI</th><th>search</th><th>analysis</th><th>generation</th><th>storage/mo</th><th>total</th><th>saving</th><th>budget</th></tr></thead>
      <tbody>{data?.novels?.map((n: any) => <tr key={n.novel_id}><td className="zh">{n.title_zh}</td><td>{n.images_found}</td><td>{n.images_analyzed}</td><td>{n.stills_used}</td><td>{n.ai_generations}</td>
        <td>{n.cost_search}</td><td>{n.cost_analysis}</td><td>{n.cost_generation}</td><td>{n.cost_storage_month.toFixed(4)}</td><td>{n.total.toFixed(4)}</td><td title={n.generation_saving_basis}>{n.generation_saving ?? "—"}</td><td>{n.budget_usd}</td></tr>)}</tbody></table>
    <table><tbody>{data?.collections?.map((c: any) => <tr key={c.slug}><td>{c.name}</td><td>{c.spent.toFixed(4)}</td><td>{c.budget ?? "—"}</td></tr>)}</tbody></table>
  </>);
}

function Failed() {
  const { data } = useApi<any>("/api/v1/illustration/failed");
  return (<>
    <table><tbody>{data?.jobs?.map((j: any) => <tr key={j.id}><td>{j.type}</td><td><Badge v={j.status} /></td><td className="muted">{j.code} {j.error}</td></tr>)}</tbody></table>
    <div>{data?.images?.map((m: any) => <div key={m.id} className="muted">{m.media_asset_id}: {m.error}</div>)}</div>
    <div>{data?.places?.map((s: any) => <div key={s.id} className="muted">ch. {s.sequence} {s.status}: {s.error}</div>)}</div>
    <div>{data?.searches?.map((r: any) => <div key={r.id} className="muted">{r.adapter} {r.error}</div>)}</div>
  </>);
}
