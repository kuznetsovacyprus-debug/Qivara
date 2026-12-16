"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { usd } from "@/lib/lab";

const show = (v: any) => (v === null || v === undefined ? "—" : Array.isArray(v) ? v.join(", ") : typeof v === "object" ? JSON.stringify(v) : String(v));

function Capabilities() {
  const models = useApi<any[]>("/api/ai/models");
  const [mid, setMid] = useState("");
  const caps = useApi<any>(mid ? `/api/ai/models/${mid}/capabilities` : null, [mid]);
  const [edit, setEdit] = useState({ key: "", value: "", status: "declared", source: "" });
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setErr(null);
    let value: any = edit.value;
    try { value = JSON.parse(edit.value); } catch { /* plain text */ }
    try { await api(`/api/ai/models/${mid}/capabilities/${edit.key}`, { method: "PUT", body: { value, status: edit.status, source: edit.source || null } }); caps.reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="panel">
      <h2>Реестр возможностей (модель на конкретном эндпоинте)</h2>
      <div className="muted">confirmed — проверено на этом эндпоинте (список провайдера, наш тест); declared — заявлено автором или в документации; unverified — не проверено: движок берёт осторожные лимиты (контекст 4096, выход 1024).</div>
      <select value={mid} onChange={(e) => setMid(e.target.value)} style={{ margin: "8px 0" }}><option value="">модель…</option>
        {models.data?.map((m) => <option key={m.id} value={m.id}>{m.model_name} {m.model_type === "machine_translation" ? "· MT" : ""}</option>)}</select>
      {caps.data && <table><thead><tr><th>свойство</th><th>значение</th><th>статус</th><th>источник</th><th>проверено</th><th>кем</th></tr></thead>
        <tbody>{Object.entries(caps.data.capabilities).map(([k, c]: any) => <tr key={k}><td className="mono">{k}</td><td>{show(c.value)}</td>
          <td><Badge v={c.status === "confirmed" ? "ok" : c.status === "declared" ? "draft" : "missing"} /> {c.status}</td>
          <td className="muted" style={{ maxWidth: 280, overflow: "hidden" }}>{c.source}</td><td className="muted">{c.checked_on}</td><td className="muted">{c.set_by}</td></tr>)}</tbody></table>}
      {mid && <div className="row" style={{ marginTop: 8 }}>
        <select value={edit.key} onChange={(e) => setEdit({ ...edit, key: e.target.value })}><option value="">свойство…</option>
          {caps.data && Object.keys(caps.data.capabilities).map((k) => <option key={k}>{k}</option>)}</select>
        <input placeholder="значение (JSON или текст)" value={edit.value} onChange={(e) => setEdit({ ...edit, value: e.target.value })} />
        <select value={edit.status} onChange={(e) => setEdit({ ...edit, status: e.target.value })}>{["confirmed", "declared", "unverified"].map((s) => <option key={s}>{s}</option>)}</select>
        <input placeholder="источник (URL)" value={edit.source} onChange={(e) => setEdit({ ...edit, source: e.target.value })} />
        <button disabled={!edit.key} onClick={save}>Сохранить (в журнал аудита)</button></div>}
      <Err e={err || models.error} />
    </div>
  );
}

export default function Engine() {
  const jobs = useApi<any[]>("/api/translation-engine/jobs");
  const [open, setOpen] = useState<string | null>(null);
  const job = useApi<any>(open ? `/api/translation-engine/jobs/${open}` : null, [open]);
  return (
    <>
      <h1>Движок перевода</h1>
      <div className="note">Translation Adapter (этап 2): задания перевода с контрольными точками, журналом вызовов и проверкой воспроизводимости. Автоматический конвейер глав к движку пока не подключён (этап 6, после реального benchmark и утверждения профилей). <Link href="/translation-lab">← Translation Lab</Link></div>
      <Capabilities />
      <div className="panel"><h2>Задания движка</h2>
        <table><thead><tr><th>создано</th><th>назначение</th><th>язык</th><th>статус</th><th>сегменты</th><th>модели</th><th>вызовы</th><th>стоимость</th><th>находки</th></tr></thead>
          <tbody>{jobs.data?.map((j) => <tr key={j.job_id} onClick={() => setOpen(j.job_id)} style={{ cursor: "pointer" }}>
            <td className="muted">{fmtDate(j.created_at)}</td><td>{j.purpose} {j.ref_type && <span className="muted">· {j.ref_type}</span>}</td><td>{j.target_lang.toUpperCase()}</td>
            <td><Badge v={j.status === "completed" ? "ok" : j.status} /> {j.status}</td><td>{j.translated}/{j.segments}</td>
            <td className="muted">{j.config.models.map((m: any) => m.model_name).join(" → ")}</td><td>{j.calls}</td><td>{usd(j.cost)}</td><td>{j.blocking_findings}/{j.findings}</td></tr>)}</tbody></table>
        <Err e={jobs.error} /></div>
      {job.data && <div className="panel"><h3>Задание {job.data.job_id.slice(0, 8)}</h3>
        <div className="row">воспроизводимость: <Badge v={job.data.reproducibility.ok ? "ok" : "failed"} />
          {Object.entries(job.data.reproducibility.checks).map(([k, v]: any) => <span key={k} className="muted">{k} {v ? "✓" : "✗"}</span>)}
          <span className="muted">глоссарий v{show(job.data.reproducibility.glossary_version)} · знания rev {show(job.data.reproducibility.knowledge_revision)} · конфиг {job.data.config_sha256.slice(0, 12)}</span></div>
        <table><thead><tr><th>#</th><th>сегменты</th><th>статус</th><th>режим</th><th>модель</th><th>попытки</th><th>стоимость</th><th>находки</th></tr></thead>
          <tbody>{job.data.chunks.map((c: any) => <tr key={c.seq}><td>{c.seq}</td><td className="mono">{c.segment_ids.join(" ")}</td><td>{c.status}</td><td>{c.mode}</td><td>{c.model}</td>
            <td className="muted">{c.attempts.map((a: any) => a.fallback ? `→ ${a.to}` : `${a.mode || ""}${a.replayed ? " (журнал)" : ""}${a.error ? ` ✗${a.error_type || ""}` : ""}${a.truncated ? " обрезано" : ""}`).join("; ")}</td>
            <td>{usd(c.cost)}</td><td>{c.findings.length}</td></tr>)}</tbody></table></div>}
    </>
  );
}
