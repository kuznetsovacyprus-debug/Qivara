"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const langs = (a?: string[]) => (a && a.length ? a.join(",") : "—");

function Report({ runId }: { runId: string }) {
  const { data, error, reload } = useApi<any>(`/api/v1/drama/check-runs/${runId}`);
  const rep = data?.report;
  if (error) return <Err e={error} />;
  if (!rep) return null;
  const slugs = rep.providers.map((p: any) => p.slug);
  return (
    <div className="panel">
      <div className="row"><b>{data.name || data.id}</b> <Badge v={data.status} /> <span className="muted">{data.pairs_done}/{data.pairs_total}</span>
        <button onClick={reload}>↻</button>
        <a href={`/api/v1/drama/check-runs/${runId}/export.csv`}>CSV</a> <a href={`/api/v1/drama/check-runs/${runId}/export.json`}>JSON</a></div>
      <h2>Coverage</h2>
      <div className="scroll"><table className="matrix"><thead><tr><th>provider</th><th>segment</th><th>checked</th><th>exact</th><th>full series</th><th>audio ru/en/?</th><th>subs ru/en/?</th><th>embed y/n/?</th><th>error rate</th><th>latency</th><th>units / cost</th><th>score</th></tr></thead>
        <tbody>{rep.providers.flatMap((p: any) => ["long", "short"].map((seg) => {
          const s = p.segments[seg];
          if (!s.checked) return null;
          return <tr key={p.slug + seg}><td>{p.slug} {p.is_mock && <span className="badge b-mock">MOCK</span>}</td><td>{seg}</td><td>{s.checked}</td><td>{s.exact_found}</td>
            <td>{s.full_series_complete} ✓ · {s.full_series_incomplete} ✗ · {s.full_series_unknown_expected} ?</td>
            <td>{s.audio.ru}/{s.audio.en}/{s.audio.unknown}</td><td>{s.subtitles.ru}/{s.subtitles.en}/{s.subtitles.unknown}</td>
            <td>{s.embed.yes}/{s.embed.no}/{s.embed.unknown}</td><td>{s.error_rate ?? "—"}</td><td>{s.avg_latency_ms ?? "—"} ms</td>
            <td>{s.cost_units} / {s.cost_amount ?? "?"}</td><td>{p.suggested_score ?? "—"}</td></tr>;
        }))}</tbody></table></div>
      <h2>Matrix</h2>
      <div className="scroll"><table className="matrix"><thead><tr><th>drama</th><th>type</th>{slugs.map((s: string) => <th key={s}>{s}</th>)}</tr></thead>
        <tbody>{rep.matrix.map((m: any) => <tr key={m.drama_id}><td>{m.title}</td><td>{m.type}</td>
          {slugs.map((s: string) => { const c = m.cells[s]; if (!c) return <td key={s}>—</td>;
            return <td key={s} title={c.error || ""}><Badge v={c.status} /> {c.episodes != null && <span>{c.episodes}/{c.expected ?? "?"}</span>}
              {c.status === "found" && <div className="muted">a:{langs(c.audio)} s:{langs(c.subtitles)}</div>}</td>; })}</tr>)}</tbody></table></div>
      <h2>Gaps ({rep.gaps.length})</h2>
      <div className="muted">{rep.gaps.map((g: any) => g.title + (g.found_only_in_mock ? " (mock only)" : "")).join(" · ")}</div>
      <h2>Suggested priority (live providers)</h2>
      <div>{rep.suggested_priority.length ? rep.suggested_priority.map((p: any) => `${p.slug}: ${p.score}`).join(" · ") : <span className="muted">no live provider results yet</span>}</div>
    </div>
  );
}

export default function QDramaTester() {
  const { t } = useT();
  const providers = useApi<any>("/api/v1/drama/providers");
  const runs = useApi<any>("/api/v1/drama/check-runs");
  const [sel, setSel] = useState<string[]>([]);
  const [segment, setSegment] = useState("both");
  const [open, setOpen] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const start = async () => {
    setErr(null);
    try { const r = await api("/api/v1/drama/check-runs", { body: { provider_ids: sel.length ? sel : null, segment, name: `UI ${new Date().toISOString().slice(0, 16)}` } }); setOpen(r.id); runs.reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <>
      <h1>{t("qd_tester")}</h1>
      <div className="note">{t("qd_tester_note")}</div>
      <div className="panel">
        <div className="row">{providers.data?.items?.map((p: any) => <label key={p.id} style={{ display: "inline-flex", gap: 4, alignItems: "center" }}>
          <input type="checkbox" checked={sel.includes(p.id)} onChange={(e) => setSel(e.target.checked ? [...sel, p.id] : sel.filter((x) => x !== p.id))} />
          {p.slug} <Badge v={p.readiness.status} /></label>)}</div>
        <div className="row" style={{ marginTop: 8 }}>
          <select value={segment} onChange={(e) => setSegment(e.target.value)}><option>both</option><option>long</option><option>short</option></select>
          <button className="primary" onClick={start}>{t("qd_run")}</button><span className="muted">no selection = all enabled providers</span></div>
        <Err e={err} />
      </div>
      <table><thead><tr><th>run</th><th>status</th><th>pairs</th><th>mock</th><th>by</th><th>created</th><th></th></tr></thead>
        <tbody>{runs.data?.items?.map((r: any) => <tr key={r.id}><td>{r.name || r.id.slice(0, 8)}</td><td><Badge v={r.status} /></td><td>{r.pairs_done}/{r.pairs_total}</td>
          <td>{r.includes_mock ? <span className="badge b-mock">MOCK</span> : ""}</td><td className="muted">{r.created_by}</td><td>{fmtDate(r.created_at)}</td>
          <td><button onClick={() => setOpen(open === r.id ? null : r.id)}>report</button></td></tr>)}</tbody></table>
      {open && <Report runId={open} />}
    </>
  );
}
