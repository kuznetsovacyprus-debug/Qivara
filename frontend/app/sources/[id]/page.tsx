"use client";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function SourceDetail({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const { data: s, error, reload } = useApi<any>(`/api/sources/${id}`);
  const [novelUrl, setNovelUrl] = useState("");
  const [chapterUrl, setChapterUrl] = useState("");
  const [useAi, setUseAi] = useState(false);
  const [analysis, setAnalysis] = useState<any>(null);
  const [cfgText, setCfgText] = useState("");
  const [report, setReport] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (fn: () => Promise<void>) => { setErr(null); setBusy(true); try { await fn(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); } };
  if (!s) return <Err e={error} />;
  const latest = s.adapters[0];
  return (
    <>
      <h1>{s.name} <Badge v={s.status} /></h1>
      <div className="panel">
        <div className="mono">{s.domain} {s.extra_domains?.join(" ")}</div>
        {(s.is_candidate || !s.collection_allowed) && <div className="row" style={{ marginBottom: 8 }}>
          <button className="primary" disabled={busy} onClick={() => run(async () => { await api(`/api/sources/${id}/approve`, { method: "POST" }); reload(); })}>{t("approve_source")}</button>
          <span className="muted">{t("approve_source_note")}</span></div>}
        <div>{t("health")}: <Badge v={s.health_status} />{s.blocked_until && <> · until {fmtDate(s.blocked_until)}</>}{s.blocked_reason && <span className="err"> {s.blocked_reason}</span>}
          {s.allowed_paths?.length > 0 && <> · paths: <span className="mono">{s.allowed_paths.join(" ")}</span></>}</div>
        <div>Collection permitted: {s.collection_allowed ? "yes" : "no"} · evidence: {s.permission_evidence || "—"} · robots.txt: {s.respect_robots_txt ? "respected" : "ignored"} · {s.rate_limit_per_minute}/min · monitor every {s.monitor_interval_minutes} min</div>
        <div className="row" style={{ marginTop: 8 }}>
          {["active", "paused", "disabled"].map((st) => <button key={st} disabled={s.status === st} onClick={() => run(async () => { await api(`/api/sources/${id}`, { method: "PATCH", body: { status: st } }); reload(); })}>{st}</button>)}
          <button onClick={() => run(async () => { const r = await api(`/api/sources/${id}/health-check`, { method: "POST" }); setErr(`health-check job ${r.job_id} queued`); })}>{t("health")}</button>
          <button disabled={busy || !s.active_adapter_id} onClick={() => run(async () => { await api(`/api/sources/${id}/heal`, { method: "POST" }); reload(); })}>{t("heal_now")}</button>
          <button disabled={busy || !s.active_adapter_id} onClick={() => run(async () => { if (!confirm(t("rollback") + "?")) return; await api(`/api/sources/${id}/adapters/rollback`, { body: { reason: "Manual rollback from admin" } }); reload(); })}>{t("rollback")}</button>
        </div>
      </div>

      <h2>{t("analyze")}</h2>
      <div className="panel">
        <div className="form-grid">
          <div><label>novel page URL</label><input value={novelUrl} onChange={(e) => setNovelUrl(e.target.value)} style={{ width: "100%" }} /></div>
          <div><label>chapter URL (optional)</label><input value={chapterUrl} onChange={(e) => setChapterUrl(e.target.value)} style={{ width: "100%" }} /></div>
          <div><label>AI-assisted (uses parser_config route)</label><input type="checkbox" checked={useAi} onChange={(e) => setUseAi(e.target.checked)} /></div>
        </div>
        <div className="row" style={{ marginTop: 8 }}>
          <button disabled={!novelUrl || busy} onClick={() => run(async () => {
            const a = await api(`/api/sources/${id}/analyze`, { body: { novel_url: novelUrl, chapter_url: chapterUrl || null, use_ai: useAi } });
            setAnalysis(a); const cfg = a.ai?.config || a.heuristic_config; if (cfg) setCfgText(JSON.stringify(cfg, null, 2));
          })}>{t("analyze")}</button>
          {analysis?.ai_error && <span className="err">AI: {analysis.ai_error.message}</span>}
          {analysis?.heuristic_error && <span className="err">{analysis.heuristic_error}</span>}
        </div>
        {analysis && <details><summary>Structure analysis</summary><pre>{JSON.stringify({ novel: analysis.novel_analysis, chapter: analysis.chapter_analysis }, null, 2)}</pre></details>}
      </div>

      <h2>{t("adapters")}</h2>
      <div className="panel">
        <label>Adapter config (declarative JSON, validated server-side)</label>
        <textarea rows={16} value={cfgText} onChange={(e) => setCfgText(e.target.value)} placeholder={latest ? JSON.stringify(latest.config, null, 2) : "{ }"} />
        <div className="row" style={{ marginTop: 8 }}>
          <button onClick={() => setCfgText(JSON.stringify(latest?.config ?? {}, null, 2))} disabled={!latest}>Load latest</button>
          <button className="primary" disabled={!cfgText || busy} onClick={() => run(async () => { await api(`/api/sources/${id}/adapters`, { body: { config: JSON.parse(cfgText), origin: analysis?.ai ? "ai_suggested" : "manual" } }); reload(); })}>Save as new version</button>
        </div>
        <Err e={err} />
        <table style={{ marginTop: 12 }}><thead><tr><th>v</th><th>{t("status")}</th><th>origin</th><th>{t("created")}</th><th>{t("actions")}</th></tr></thead>
          <tbody>{s.adapters.map((a: any) => <tr key={a.id}><td>{a.version}{s.active_adapter_id === a.id && " ★"}</td><td><Badge v={a.status} /></td><td>{a.origin}</td><td>{fmtDate(a.created_at)}</td>
            <td className="row">
              <button disabled={!novelUrl || busy} title="needs novel page URL above" onClick={() => run(async () => { setReport(await api(`/api/sources/${id}/adapters/${a.id}/test`, { body: { novel_url: novelUrl, sample_chapters: 3 } })); reload(); })}>{t("test")}</button>
              <button disabled={!["validated", "active"].includes(a.status)} onClick={() => run(async () => { await api(`/api/sources/${id}/adapters/${a.id}/activate`, { method: "POST" }); reload(); })}>{t("activate")}</button>
              <button onClick={() => setReport(a.validation_report)}>last report</button>
            </td></tr>)}</tbody></table>
      </div>

      {report && <div className="panel">
        <h2>Test report: {report.ok ? <Badge v="ok" /> : <Badge v="failed" />}</h2>
        {report.errors?.map((e: string) => <div key={e} className="err">{e}</div>)}
        {report.warnings?.map((w: string) => <div key={w} className="muted">⚠ {w}</div>)}
        {report.metadata && <pre>{JSON.stringify({ ...report.metadata, chapter_count: report.chapter_count, locked: report.locked_count, toc_pages: report.toc_pages, first_titles: report.first_titles }, null, 2)}</pre>}
        {report.chapters?.map((c: any) => <div key={c.url} className="cols2" style={{ marginTop: 12 }}>
          <div><b>{c.title}</b> — raw ({c.pages} page(s))<pre>{c.raw_preview}</pre></div>
          <div><b>cleaned</b> ({c.paragraphs} paragraphs, {c.chars} chars)<div className="panel zh">{c.clean_preview.map((p: string, i: number) => <p key={i}>{p}</p>)}</div></div>
        </div>)}
      </div>}

      <h2>{t("self_healing")}</h2>
      <div className="panel">
        <div className="muted" style={{ marginBottom: 8 }}>{t("heal_note")}</div>
        <table><thead><tr><th>{t("created")}</th><th>{t("status")}</th><th>reason</th><th>candidates</th><th>new version</th></tr></thead>
          <tbody>{(s.heals ?? []).map((h: any) => <tr key={h.id}><td>{fmtDate(h.created_at)}</td><td><Badge v={h.status} /></td>
            <td className="err">{(h.error || h.reason || "").slice(0, 240)}</td>
            <td>{h.candidates.map((c: any, i: number) => <div key={i}><Badge v={c.ok ? "ok" : "failed"} /> {c.origin}{c.skipped && <span className="muted"> — {c.skipped}</span>}
              {c.changes?.length > 0 && <span className="mono"> {c.changes.map((x: any) => `${x.field}: ${x.from} → ${x.to ?? "—"}`).join("; ")}</span>}
              {c.checks && <details><summary>checks</summary>{c.checks.map((k: any) => <div key={k.check}><Badge v={k.ok ? "ok" : "failed"} /> {k.check}: {k.detail}</div>)}</details>}</div>)}</td>
            <td>{h.new_adapter_id ? `v${s.adapters.find((a: any) => a.id === h.new_adapter_id)?.version ?? "?"}` : "—"}</td></tr>)}</tbody></table>
      </div>

      <h2>{t("health")}</h2>
      <table><tbody>{s.health.map((h: any, i: number) => <tr key={i}><td>{fmtDate(h.checked_at)}</td><td><Badge v={h.ok ? "ok" : "failed"} /></td><td>{h.kind}</td><td className="mono">{h.url}</td><td>{h.latency_ms} ms</td><td className="err">{h.error}</td></tr>)}</tbody></table>
    </>
  );
}
