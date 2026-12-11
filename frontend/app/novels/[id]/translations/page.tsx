"use client";
import Link from "next/link";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const LOCALES = ["ru", "en"];

export default function Translations({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const { data, error, reload } = useApi<any>(`/api/v1/novels/${id}/translations`);
  const [range, setRange] = useState({ from: 1, to: 1 });
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const run = async (path: string, body: any) => {
    setErr(null); setMsg(null);
    try { const r = await api(path, { body }); setMsg(JSON.stringify(r.queued ?? r)); reload(); } catch (e) { setErr((e as Error).message); }
  };
  if (!data) return <Err e={error} />;
  return (
    <>
      <h1>{t("translations")} <Link href={`/novels/${id}`} className="muted">←</Link></h1>
      <div className="panel">
        <div className="row">
          {LOCALES.map((l) => <span key={l}><b>{l.toUpperCase()}</b>: {Object.entries(data.by_locale[l] || {}).map(([s, c]: any) => <span key={s}> <Badge v={s} /> {c}</span>)}</span>)}
          <span className="muted">cost {data.cost.toFixed(4)}</span>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <label>from <input type="number" min={1} value={range.from} onChange={(e) => setRange({ ...range, from: Number(e.target.value) })} style={{ width: 70 }} /></label>
          <label>to <input type="number" min={1} value={range.to} onChange={(e) => setRange({ ...range, to: Number(e.target.value) })} style={{ width: 70 }} /></label>
          <button className="primary" onClick={() => run(`/api/v1/novels/${id}/translate`, { from_sequence: range.from, to_sequence: range.to, locales: LOCALES })}>{t("translate")} RU + EN</button>
        </div>
        <div className="muted" style={{ marginTop: 6 }}>{t("translation_note")}</div>
        {msg && <div>{msg}</div>}
        <Err e={err} />
      </div>
      <table><thead><tr><th>#</th><th>chapter</th>{LOCALES.map((l) => <th key={l}>{l.toUpperCase()}</th>)}<th></th></tr></thead>
        <tbody>{data.chapters.map((c: any) => <tr key={c.id}>
          <td>{c.sequence}</td><td className="zh">{c.title_zh}</td>
          {LOCALES.map((l) => { const s = c.locales[l]; return <td key={l}>{s ? <><Badge v={s.status} /><div className="muted" style={{ maxWidth: 320 }}>{s.reason}</div></> : <span className="muted">—</span>}
            <button onClick={() => run(`/api/v1/chapters/${c.id}/translate`, { locales: [l], force: !!s && ["qa", "failed", "review_required"].includes(s.status) })}>
              {s && ["qa", "failed", "review_required"].includes(s.status) ? t("retranslate") : t("translate")}</button></td>; })}
          <td><Link href={`/novels/${id}/chapters/${c.id}/translate`}>{t("parallel_editor")}</Link></td>
        </tr>)}</tbody></table>
    </>
  );
}
