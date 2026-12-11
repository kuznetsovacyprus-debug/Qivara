"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const BATCHES: [string, string, boolean][] = [
  ["find_originals", "Find All Original Novels", true], ["match_existing", "Match Existing Novels", false],
  ["add_missing", "Add Missing Novels to Factory", false], ["calculate_costs", "Calculate Translation Costs", false],
  ["start_translations", "Start Approved Translations", true], ["retry_failed", "Retry Failed Jobs", false],
  ["refresh_links", "Refresh All Adaptation Links", false],
];
const INITIAL = "chinese-drama-adaptations-2026";
const pct = (a: any) => a ? `${a.ready_chapters}/${a.published_chapters}` : "—";

export default function Pipeline() {
  const { t } = useT();
  const [col, setCol] = useState(INITIAL);
  const { data: rows, error, reload } = useApi<any[]>(`/api/v1/adaptation/pipeline${col ? `?collection=${col}` : ""}`);
  const { data: batches, reload: reloadB } = useApi<any[]>("/api/v1/adaptation/batches");
  const { data: cols } = useApi<any[]>("/api/v1/adaptation/collections");
  const { data: integ } = useApi<any>("/api/v1/adaptation/integration");
  const { data: st, reload: reloadS } = useApi<any>("/api/v1/adaptation/settings");
  const [err, setErr] = useState<string | null>(null);
  const [cap, setCap] = useState("1.00");
  const [w, setW] = useState<any>(null);
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const startBatch = (kind: string, paid: boolean) => run(async () => {
    if (paid && !confirm(`${kind}: ${t("paid_confirm")} $${cap}`)) return;
    await api("/api/v1/adaptation/batches", { body: { kind, collection: col || null, max_cost: paid ? Number(cap) : null } });
    reloadB(); reload();
  });
  const ctl = (id: string, a: string) => run(async () => { await api(`/api/v1/adaptation/batches/${id}/${a}`, { body: a === "resume" ? { max_cost: Number(cap) } : {} }); reloadB(); });
  const weights = w ?? st?.settings?.adaptation_priority_weights;

  return (
    <>
      <h1>Drama–Novel Pipeline</h1>
      <div className="panel">
        <div className="muted">{t("pipeline_note")}</div>
        <div className="row" style={{ marginTop: 8 }}>
          <label>{t("collection")} <select value={col} onChange={(e) => setCol(e.target.value)}>
            <option value="">{t("all")}</option>
            {[INITIAL, ...(cols || []).map((c) => c.slug).filter((s: string) => s !== INITIAL)].map((s) => <option key={s} value={s}>{s}</option>)}
          </select></label>
          <Link href="/adaptation/discovery">Drama-Driven Discovery →</Link>
          <span className="muted">Drama API: {integ ? (integ.drama_configured ? "✓" : t("not_configured")) : "…"} · inbound: {integ ? (integ.drama_inbound_configured ? "✓" : t("not_configured")) : "…"}</span>
        </div>
        <div className="row" style={{ marginTop: 8, flexWrap: "wrap" }}>
          {BATCHES.map(([k, label, paid]) => <button key={k} onClick={() => startBatch(k, paid)}>{label}{paid ? " ($)" : ""}</button>)}
          <label>{t("max_cost")} $ <input style={{ width: 70 }} value={cap} onChange={(e) => setCap(e.target.value)} /></label>
        </div>
        <Err e={err || error} />
      </div>
      {batches && batches.length > 0 && <table><thead><tr><th>batch</th><th>status</th><th>progress</th><th>spent / cap</th><th></th></tr></thead>
        <tbody>{batches.slice(0, 8).map((b) => <tr key={b.id}><td>{b.kind}</td><td><Badge v={b.status} /> {b.error && <span className="muted">{b.error}</span>}</td>
          <td>{b.cursor}/{b.total} {Object.entries(b.counts).map(([k, v]) => `${k}:${v}`).join(" ")}</td>
          <td>${b.spent.toFixed(4)}{b.max_cost != null && ` / $${b.max_cost}`}</td>
          <td>{["queued", "running"].includes(b.status) && <button onClick={() => ctl(b.id, "pause")}>⏸</button>}
            {["paused", "stopped_budget"].includes(b.status) && <button onClick={() => ctl(b.id, "resume")}>▶</button>}
            {!["completed", "cancelled"].includes(b.status) && <button onClick={() => ctl(b.id, "cancel")}>✕</button>}</td></tr>)}</tbody></table>}
      <div style={{ overflowX: "auto" }}>
      <table><thead><tr><th></th><th>{t("drama")}</th><th>{t("premiere")}</th><th>{t("popularity")}</th><th>{t("original_novel")}</th><th>{t("chapters")}</th>
        <th>{t("link")}</th><th>{t("import")}</th><th>EN</th><th>RU</th><th>{t("prep_cost")}</th><th>{t("publication")}</th><th>{t("priority")}</th><th>{t("problems")}</th></tr></thead>
        <tbody>{rows?.map((r) => <tr key={r.factory_drama_id}>
          <td>{r.poster_url && <img src={r.poster_url} alt="" style={{ width: 40 }} />}</td>
          <td><b>{r.title_en || r.title_ru}</b><div className="zh">{r.title_zh}</div><div className="muted">{r.title_ru}</div></td>
          <td>{r.premiere_date || "—"} <Badge v={r.release_status} /></td>
          <td className="muted">{Object.entries(r.popularity || {}).map(([k, v]: any) => <div key={k}>{k}: {v.value}</div>)}</td>
          <td className="zh">{r.novel_title_zh || <span className="muted">{r.search_status}</span>}<div className="muted">{r.author_zh}</div>
            {r.novel_source_url && <a href={r.novel_source_url} target="_blank" rel="noreferrer">src</a>}</td>
          <td>{r.chapters ?? "—"} {r.publication_status && <span className="muted">{r.publication_status}</span>}</td>
          <td><Badge v={r.match_status} /> {r.relationship === "original_screenplay" && <Badge v="original_screenplay" />}</td>
          <td>{r.in_factory ? <Badge v={r.import_status || "in_factory"} /> : "—"}</td>
          <td title="ready/published">{pct(r.progress?.en)}</td><td title="ready/published">{pct(r.progress?.ru)}</td>
          <td>{r.prep_cost_estimate != null ? `$${r.prep_cost_estimate}` : "—"}{r.spent ? <div className="muted">spent ${r.spent.toFixed(2)}</div> : null}</td>
          <td className="muted">EN {r.publication?.en} · RU {r.publication?.ru}</td>
          <td>{r.priority ?? "—"}{r.manual_priority != null && " ✎"} <div className="muted">{r.priority_queue}</div></td>
          <td className="err">{r.problems.join("; ")} {r.work_id && <Link href={`/adaptation/works/${r.work_id}`}>→</Link>}</td></tr>)}</tbody></table>
      </div>
      <h2>{t("priority_weights")}</h2>
      {weights && <div className="panel"><div className="form-grid">
        {Object.entries(weights).map(([k, v]: any) => <div key={k}><label>{k}</label><input value={v} onChange={(e) => setW({ ...weights, [k]: e.target.value })} /></div>)}
      </div>
        <button className="primary" style={{ marginTop: 8 }} onClick={() => run(async () => {
          await api("/api/v1/adaptation/settings", { method: "PUT", body: { adaptation_priority_weights: Object.fromEntries(Object.entries(weights).map(([k, v]) => [k, Number(v)])) } });
          setW(null); reloadS(); reload();
        })}>{t("save")}</button>
        <div className="muted">{t("weights_note")}</div></div>}
    </>
  );
}
