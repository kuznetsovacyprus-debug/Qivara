"use client";
import Link from "next/link";
import { use, useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const CRIT: [string, string][] = [["accuracy", "1. Точность"], ["literary", "2. Литературность"], ["style", "3. Стиль автора"],
  ["names", "4. Имена"], ["terminology", "5. Термины"], ["completeness", "6. Без пропусков и выдумок"]];

export default function BenchmarkRun({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { t } = useT();
  const { data, error, reload } = useApi<any>(`/api/ai/benchmarks/${id}`);
  const [err, setErr] = useState<string | null>(null);
  const [view, setView] = useState<string>("");
  const [scores, setScores] = useState<Record<string, any>>({});
  const post = async (path: string, body: any = {}) => {
    setErr(null);
    try { await api(path, { body }); reload(); } catch (e) { setErr((e as Error).message); }
  };
  if (!data) return <Err e={error} />;
  const src = data.sources[0];
  const shown = data.results.filter((r: any) => !view || r.locale === view);
  return (
    <>
      <h1>{data.name} <Badge v={data.status} /> <Link href="/ai/benchmarks" className="muted">←</Link></h1>
      <div className="panel">
        <div>{t("estimate_cost")}: <b>${data.estimated_cost.toFixed(4)}</b> <span className="muted">({data.estimate?.chinese_chars} Chinese chars, {data.estimate?.note})</span> · actual ${data.actual_cost.toFixed(4)}</div>
        {data.status === "awaiting_approval" && <div className="row" style={{ marginTop: 8 }}>
          <button className="primary" onClick={() => post(`/api/ai/benchmarks/${id}/approve`)}>{t("approve_run")}</button>
          <button onClick={() => post(`/api/ai/benchmarks/${id}/cancel`)}>{t("reject")}</button></div>}
        {data.error && <div className="muted">{data.error}</div>}
        <Err e={err} />
      </div>
      <h2>Summary</h2>
      <table><thead><tr><th>model</th><th>lang</th>{CRIT.map(([k, l]) => <th key={k}>{l}</th>)}<th>7. $/1000 chars</th><th>8. $/chapter</th><th>9. s/chapter</th><th>missing</th><th>CN left</th></tr></thead>
        <tbody>{data.summary?.models?.map((m: any) => <tr key={m.model_name + m.locale}><td>{m.provider}/<b>{m.model_name}</b></td><td>{m.locale}</td>
          {CRIT.map(([k]) => <td key={k}>{m.judge[k] ?? "—"}{m.manual[k] !== undefined && <div className="muted">manual {m.manual[k]}</div>}{k === "names" && m.name_consistency !== null && <div className="muted">auto {Math.round(m.name_consistency * 100)}%</div>}</td>)}
          <td>{m.cost_per_1000_chars !== null ? `$${m.cost_per_1000_chars.toFixed(5)}` : "—"}</td><td>${m.cost_per_chapter.toFixed(4)}</td><td>{m.seconds_per_chapter}</td>
          <td>{m.missing_blocks}</td><td>{m.chinese_remnants}</td></tr>)}</tbody></table>
      <div className="row" style={{ margin: "8px 0" }}>{["", ...data.locales].map((l: string) => <button key={l} className={view === l ? "primary" : ""} onClick={() => setView(l)}>{l ? l.toUpperCase() : "all"}</button>)}</div>
      {src && <table className="parallel"><thead><tr><th>中文</th>{shown.map((r: any) => <th key={r.id}>{r.model_name} {r.locale.toUpperCase()} {r.status !== "done" && <Badge v={r.status} />}</th>)}</tr></thead>
        <tbody>{src.blocks.map((b: any) => <tr key={b.block_id}><td className="zh" style={{ whiteSpace: "pre-wrap" }}>{b.text}</td>
          {shown.map((r: any) => <td key={r.id} style={{ whiteSpace: "pre-wrap" }}>{r.final_blocks[b.block_id] ?? <span className="muted">— missing —</span>}</td>)}</tr>)}</tbody></table>}
      <h2>Manual scores (1–10)</h2>
      <table><thead><tr><th>model</th>{CRIT.map(([k, l]) => <th key={k}>{l}</th>)}<th></th></tr></thead>
        <tbody>{data.results.map((r: any) => <tr key={r.id}><td>{r.model_name} {r.locale}{r.judge_scores?.notes && <div className="muted" style={{ maxWidth: 260 }}>judge: {r.judge_scores.notes}</div>}</td>
          {CRIT.map(([k]) => <td key={k}><input type="number" min={1} max={10} style={{ width: 52 }} value={scores[r.id]?.[k] ?? r.manual_scores?.[k] ?? ""}
            onChange={(e) => setScores({ ...scores, [r.id]: { ...(scores[r.id] || r.manual_scores || {}), [k]: Number(e.target.value) } })} /></td>)}
          <td><button onClick={() => post(`/api/ai/benchmarks/results/${r.id}/scores`, scores[r.id] || {})}>save</button></td></tr>)}</tbody></table>
    </>
  );
}
