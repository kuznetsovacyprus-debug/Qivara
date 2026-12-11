"use client";
import Link from "next/link";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

function val(f: any, names: Record<string, string>) {
  if (f.object_entity_id) return names[f.object_entity_id] || f.object_entity_id.slice(0, 8);
  return f.value?.zh ?? f.value?.text ?? JSON.stringify(f.value);
}

export default function Memory({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const [tab, setTab] = useState<"entities" | "facts" | "review" | "reader">("entities");
  const [factStatus, setFactStatus] = useState("proposed");
  const [pos, setPos] = useState({ sequence: 1, locale: "ru" });
  const [names, setNames] = useState<Record<string, string>>({});
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const { data: ov, error, reload: reloadOv } = useApi<any>(`/api/v1/novels/${id}/knowledge`);
  const { data: ents, reload: reloadE } = useApi<any>(`/api/v1/novels/${id}/knowledge/entities`);
  const { data: facts, reload: reloadF } = useApi<any>(`/api/v1/novels/${id}/knowledge/facts?status=${factStatus}`);
  const { data: rv, reload: reloadR } = useApi<any>(`/api/v1/novels/${id}/knowledge/review`);
  const { data: reader } = useApi<any>(tab === "reader" ? `/api/v1/novels/${id}/knowledge/at?sequence=${pos.sequence}&locale=${pos.locale}` : null, [tab]);
  const zh: Record<string, string> = Object.fromEntries((ents?.items || []).map((e: any) => [e.id, e.name_zh]));
  const reloadAll = () => { reloadOv(); reloadE(); reloadF(); reloadR(); };
  const act = async (path: string, body: any) => {
    setErr(null); setMsg(null);
    try { await api(path, { body }); reloadAll(); } catch (e) { setErr((e as Error).message); }
  };
  const analyze = async () => {
    setErr(null);
    try { const r = await api(`/api/v1/novels/${id}/knowledge/analyze`, { body: {} }); setMsg(r.queued ? `chapter ${r.sequence} queued` : r.reason || "already queued"); }
    catch (e) { setErr((e as Error).message); }
  };
  if (!ov) return <Err e={error} />;
  const c = ov.counts;
  return (
    <>
      <h1>{t("memory")} <Link href={`/novels/${id}`} className="muted">←</Link></h1>
      <div className="panel">
        <div className="row">
          <span>analyzed through ch. <b>{ov.analyzed_through_sequence}</b></span>
          <span className="muted">knowledge rev {ov.knowledge_revision} · glossary v{ov.glossary_version}</span>
          <span>{t("entities")}: {c.entities} (+{c.candidates} candidates)</span>
          <span>{t("facts")}: {c.facts_approved} approved / {c.facts_proposed} proposed / {c.facts_stale} stale</span>
          <span>{t("review_queue")}: {c.review_open}</span>
          <button onClick={analyze}>{t("analyze_next")}</button>
        </div>
        <div className="muted" style={{ marginTop: 6 }}>{t("memory_note")}</div>
        {ov.runs?.some((r: any) => r.is_mock) && <div className="muted">{t("mock_note")}</div>}
        {msg && <div>{msg}</div>}
        <Err e={err} />
      </div>
      <div className="row" style={{ margin: "8px 0" }}>
        {(["entities", "facts", "review", "reader"] as const).map((k) =>
          <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>
            {t(k === "review" ? "review_queue" : k === "reader" ? "reader_view" : k)}</button>)}
      </div>

      {tab === "entities" && <table><thead><tr><th>zh</th><th>kind</th><th>first</th><th>status</th><th>RU</th><th>EN</th><th>aliases</th><th></th></tr></thead>
        <tbody>{ents?.items.map((e: any) => <tr key={e.id}>
          <td className="zh">{e.name_zh}<div className="muted">{e.pinyin}</div></td><td>{e.kind}</td><td>ch. {e.first_sequence}</td>
          <td><Badge v={e.status} /> <span className="muted">{e.confidence?.toFixed(2)}</span></td>
          {(["ru", "en"] as const).map((loc) => { const l = e.localizations[loc]; return <td key={loc}>
            {l ? <>{l.name} <Badge v={l.status} /> <span className="muted">v{l.version}</span></> : <span className="muted">—</span>}
            <div className="row">
              <input style={{ width: 120 }} placeholder={l?.name || ""} value={names[`${e.id}:${loc}`] || ""} onChange={(ev) => setNames({ ...names, [`${e.id}:${loc}`]: ev.target.value })} />
              {l?.status !== "locked" && <button onClick={() => act(`/api/v1/knowledge/entities/${e.id}/localizations/propose`, { locale: loc, name: names[`${e.id}:${loc}`] })}>{t("propose_name")}</button>}
              <button onClick={() => act(`/api/v1/knowledge/entities/${e.id}/localizations/lock`, { locale: loc, name: names[`${e.id}:${loc}`] || null })}>{t("lock_name")}</button>
            </div></td>; })}
          <td className="zh">{e.aliases.map((a: any) => <div key={a.id}>{a.alias_zh} <span className="muted">{a.kind} · ch.{a.reveal_sequence}</span> <Badge v={a.review_status} />
            {a.review_status !== "approved" && <button onClick={() => act(`/api/v1/knowledge/aliases/${a.id}/status`, { status: "approved" })}>{t("approve")}</button>}</div>)}</td>
          <td>{e.status === "candidate" && <><button onClick={() => act(`/api/v1/knowledge/entities/${e.id}/status`, { status: "active" })}>{t("approve")}</button>
            <button onClick={() => act(`/api/v1/knowledge/entities/${e.id}/status`, { status: "rejected" })}>{t("reject")}</button></>}</td>
        </tr>)}</tbody></table>}

      {tab === "facts" && <>
        <select value={factStatus} onChange={(e) => setFactStatus(e.target.value)}>{["proposed", "approved", "rejected", "stale"].map((s) => <option key={s}>{s}</option>)}</select>
        <table><thead><tr><th>ch.</th><th>subject</th><th>predicate</th><th>value</th><th>mode</th><th>conf.</th><th>evidence</th><th></th></tr></thead>
          <tbody>{facts?.items.map((f: any) => <tr key={f.id}>
            <td>{f.reveal_sequence}:{f.reveal_block_order}</td><td className="zh">{zh[f.subject_entity_id]}</td>
            <td>{f.predicate} {f.hidden && <Badge v="hidden" />}</td><td className="zh">{val(f, zh)}</td>
            <td>{f.narrative_mode}{f.event_time?.zh && <span className="muted zh"> {f.event_time.zh}</span>}</td>
            <td>{f.confidence?.toFixed(2)}</td>
            <td className="muted">{f.evidence.map((ev: any, i: number) => <div key={i}><Link href={`/novels/${id}/chapters/${ev.chapter_id}`}>ch.{ev.sequence} r{ev.source_revision}</Link> {ev.block_id}</div>)}</td>
            <td>{f.review_status !== "approved" && <button onClick={() => act(`/api/v1/knowledge/facts/${f.fact_id}/status`, { status: "approved" })}>{t("approve")}</button>}
              {f.review_status !== "rejected" && <button onClick={() => act(`/api/v1/knowledge/facts/${f.fact_id}/status`, { status: "rejected" })}>{t("reject")}</button>}</td>
          </tr>)}</tbody></table></>}

      {tab === "review" && <table><thead><tr><th>kind</th><th>details</th><th>created</th><th></th></tr></thead>
        <tbody>{rv?.items.map((r: any) => <tr key={r.id}>
          <td><Badge v={r.kind} /></td><td className="zh muted" style={{ maxWidth: 600, whiteSpace: "pre-wrap" }}>{JSON.stringify(r.details)}</td>
          <td>{fmtDate(r.created_at)}</td>
          <td><button onClick={() => act(`/api/v1/knowledge/review/${r.id}`, { status: "resolved" })}>{t("resolve")}</button>
            <button onClick={() => act(`/api/v1/knowledge/review/${r.id}`, { status: "dismissed" })}>{t("hold")}</button></td>
        </tr>)}</tbody></table>}

      {tab === "reader" && <>
        <div className="row">
          <label>chapter <input type="number" min={1} value={pos.sequence} onChange={(e) => setPos({ ...pos, sequence: Number(e.target.value) || 1 })} style={{ width: 80 }} /></label>
          <select value={pos.locale} onChange={(e) => setPos({ ...pos, locale: e.target.value })}><option>ru</option><option>en</option></select>
          <span className="muted">knowledge before chapter {pos.sequence} begins (rev {reader?.knowledge_revision})</span>
        </div>
        <table><thead><tr><th>name</th><th>kind</th><th>state</th><th>aliases</th></tr></thead>
          <tbody>{reader?.entities.map((e: any) => <tr key={e.entity_id}>
            <td>{e.name} {e.name_status !== "locked" && <Badge v={e.name_status} />}</td><td>{e.kind}</td>
            <td className="zh">{Object.entries(e.state || {}).map(([k, v]: any) => <div key={k}>{k}: {v.entity_id ? (reader.entities.find((x: any) => x.entity_id === v.entity_id)?.name ?? "?") : (v.value?.zh ?? JSON.stringify(v.value))} <span className="muted">ch.{v.since_sequence}</span></div>)}</td>
            <td className="zh">{(e.aliases || []).map((a: any) => a.alias_zh).join(", ")}</td>
          </tr>)}</tbody></table></>}
    </>
  );
}
