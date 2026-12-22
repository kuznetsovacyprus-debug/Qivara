"use client";
import { useParams } from "next/navigation";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { CRIT_RU, FINDING_RU, KIND_RU, usd } from "@/lib/lab";

const SEV: Record<string, string> = { missing_block: "#fee4e2", empty_text: "#fee4e2", chinese_remnant: "#fee4e2",
  truncated: "#fee4e2", name_mismatch: "#fde68a", term_missing: "#fef0c7", too_long: "#e0e7ff" };

function Review({ run, meta, onSaved }: { run: any; meta: any; onSaved: () => void }) {
  const crit = Object.keys(CRIT_RU);
  const [scores, setScores] = useState<Record<string, string>>(Object.fromEntries(crit.map((k) => [k, run.human_scores?.[k] ?? ""])));
  const [ctype, setCtype] = useState(""); const [cblock, setCblock] = useState(""); const [note, setNote] = useState(run.human_note || "");
  const [err, setErr] = useState<string | null>(null);
  const save = async () => {
    setErr(null);
    try {
      await api(`/api/lab/runs/${run.id}/review`, { method: "PUT", body: {
        scores: Object.fromEntries(Object.entries(scores).filter(([, v]) => v !== "").map(([k, v]) => [k, Number(v)])),
        critical: ctype ? [...(run.human_critical || []), { type: ctype, block_id: cblock || null, note }] : run.human_critical || [], note,
      } });
      onSaved();
    } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="panel" style={{ background: "#fafafa" }}>
      <b>Ручная оценка редактора · вариант {run.blind_label}{run.repeat > 1 ? ` · повтор ${run.repeat}` : ""}</b>
      <div className="form-grid">{crit.map((k) => <label key={k}>{CRIT_RU[k]} <input type="number" min={0} max={10} step={0.5} value={scores[k]}
        onChange={(e) => setScores({ ...scores, [k]: e.target.value })} style={{ width: 60 }} /></label>)}</div>
      <div className="row" style={{ marginTop: 6 }}>
        <select value={ctype} onChange={(e) => setCtype(e.target.value)}><option value="">+ критическая ошибка…</option>
          {meta?.critical_types?.map((c: string) => <option key={c} value={c}>{c}</option>)}</select>
        <input placeholder="сегмент" value={cblock} onChange={(e) => setCblock(e.target.value)} style={{ width: 80 }} />
        <input placeholder="заметка" value={note} onChange={(e) => setNote(e.target.value)} style={{ width: 300 }} />
        <button className="primary" onClick={save}>Сохранить оценку</button>
      </div>
      <Err e={err} />
    </div>
  );
}

export default function Experiment() {
  const { id } = useParams<{ id: string }>();
  const exp = useApi<any>(`/api/lab/experiments/${id}`);
  const rubrics = useApi<any[]>("/api/lab/rubrics");
  const [sample, setSample] = useState<string | null>(null);
  const smp: string | null = sample || exp.data?.summary?.samples?.[0]?.key || null;
  const runs = useApi<any>(smp ? `/api/lab/experiments/${id}/runs?sample=${smp}` : null, [smp]);
  const [err, setErr] = useState<string | null>(null);
  const [confirm, setConfirm] = useState("");
  const [tier, setTier] = useState({ key: "", tier: "balanced", genre: "", note: "" });
  const [reviewing, setReviewing] = useState<string | null>(null);
  const e = exp.data;
  const act = async (path: string, body: any = {}) => {
    setErr(null);
    try { await api(path, { body }); exp.reload(); runs.reload(); } catch (x) { setErr((x as Error).message); }
  };
  if (!e) return <><h1>Эксперимент</h1><Err e={exp.error} /></>;
  const s = e.summary;
  const rubric = rubrics.data?.find((r) => r.version === e.rubric);
  const src = smp ? runs.data?.samples?.[smp] : null;
  const rs: any[] = runs.data?.runs || [];
  const lock = new Set((src?.identity_lock || []).map((m: any) => m.surface));
  const mark = (zh: string) => {
    const terms = (src?.terms || []).map((t: any) => t.source).concat([...lock]);
    if (!terms.length) return zh;
    const parts = zh.split(new RegExp(`(${terms.map((t: string) => t.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`));
    return parts.map((p, i) => terms.includes(p) ? <mark key={i} style={{ background: lock.has(p) ? "#fde68a" : "#dbeafe" }}>{p}</mark> : p);
  };
  return (
    <>
      <h1>{e.title}</h1>
      <div className="row"><Badge v={e.status} /> <span>CN → {e.target_lang.toUpperCase()}</span>
        {e.blind && !e.revealed_at && <Badge v="blind" />} <span className="muted">рубрика {e.rubric} · повторы {e.repeats} · конфигурация {e.config_sha256.slice(0, 12)}</span></div>
      {e.reason && <div className="err">{e.reason}</div>}
      <div className="grid" style={{ margin: "12px 0" }}>
        <div className="stat"><div className="k">Прогноз (до запуска)</div><div className="v">{usd(e.estimate?.total)}</div><div className="k">{e.estimate?.units} прогонов · {e.estimate?.han} иероглифов</div></div>
        <div className="stat"><div className="k">Фактически потрачено</div><div className="v">{usd(e.spent)}</div><div className="k">макс. бюджет {e.max_budget === null ? "—" : usd(e.max_budget)}</div></div>
        <div className="stat"><div className="k">Модели</div><div className="v">{e.estimate?.paid_models ? "платные" : "mock / бесплатно"}</div><div className="k">судьи: {e.judges.length}</div></div>
        <div className="stat"><div className="k">Утверждён</div><div className="v" style={{ fontSize: 15 }}>{e.approved_by || "—"}</div><div className="k">{fmtDate(e.approved_at)}</div></div>
      </div>
      <div className="panel row">
        {e.status === "draft" && <>{e.estimate?.paid_models && <input placeholder={`подтвердите сумму ${e.estimate.total}`} value={confirm} onChange={(x) => setConfirm(x.target.value)} />}
          <button className="primary" onClick={() => act(`/api/lab/experiments/${id}/approve`, { confirm_total: confirm ? Number(confirm) : null })}>Утвердить прогноз</button></>}
        {(e.status === "approved" || e.status === "held") && <button className="primary" onClick={() => act(`/api/lab/experiments/${id}/run`)}>{e.status === "held" ? "Продолжить" : "Запустить"}</button>}
        {e.blind && !e.revealed_at && <button onClick={() => act(`/api/lab/experiments/${id}/reveal`)}>Раскрыть модели</button>}
        {!["completed", "cancelled"].includes(e.status) && <button onClick={() => act(`/api/lab/experiments/${id}/cancel`)}>Отменить</button>}
        <a href={`/api/lab/experiments/${id}/report`} target="_blank" rel="noreferrer">Отчёт (JSON)</a>
        <Err e={err} />
      </div>

      <h2>Результаты по конфигурациям</h2>
      <div className="muted">Сначала конфигурации без критических ошибок; критические ошибки, потеря текста и нарушения Identity Lock считаются отдельно и не скрываются средним баллом. Победитель автоматически не назначается.</div>
      <div className="scroll"><table className="matrix"><thead><tr><th>вариант</th><th>конфигурация</th><th>качество</th><th>основа</th><th>судьи</th><th>ручная</th><th>авто</th><th>крит.</th><th>ошибки</th><th>стабильность σ</th><th>правка ред.</th>
        <th>перевод</th><th>повторы</th><th>редактура</th><th>QA/судьи</th><th>итого факт</th><th>прогноз</th><th>$/1000 иер.</th><th>$/глава</th><th>новелла (прогноз)</th><th>токены</th><th>время</th></tr></thead>
        <tbody>{s.configs.map((c: any) => <tr key={c.key} style={c.has_critical ? { background: "#fff5f5" } : {}}>
          <td><b>{c.blind_label}</b></td><td>{s.blind ? "скрыто" : <>{c.label}<div className="muted">{KIND_RU[c.kind]}</div></>}</td>
          <td><b>{c.quality ?? "—"}</b>{c.preliminary && <div className="muted">предварительно</div>}</td><td className="muted">{c.evidence.join(", ")}</td>
          <td>{c.judge ?? "—"}</td><td>{c.human ?? "—"}</td><td>{c.auto ?? "—"}</td>
          <td>{c.critical_errors ? <Badge v="critical" /> : null} {c.critical_errors}</td><td>{c.errors_found}</td>
          <td className="muted">{c.stability_sd ? Object.values(c.stability_sd).join(" / ") : "—"}</td><td>{c.edit_volume === null ? "—" : `${Math.round(c.edit_volume * 100)}%`}</td>
          <td>{usd(c.cost_actual.translate)}</td><td>{usd(c.cost_actual.retries)}</td><td>{usd(c.cost_actual.edit)}</td><td>{usd(c.cost_actual.judge)}</td>
          <td><b>{usd(c.cost_actual.total)}</b></td><td className="muted">{usd(c.cost_forecast?.total)}</td><td>{usd(c.per_1000_han)}</td><td>{usd(c.per_chapter)}</td>
          <td>{usd(c.per_novel_forecast)}</td><td className="muted">{c.tokens.input}/{c.tokens.output}</td><td className="muted">{Math.round(c.time_ms / 100) / 10}s</td></tr>)}</tbody></table></div>
      {rubric && <div className="muted">Веса ({rubric.version}): {Object.entries(rubric.weights).map(([k, v]) => `${CRIT_RU[k] || k} ${v}%`).join(" · ")}</div>}

      {!s.blind && e.status === "completed" && <div className="panel" style={{ marginTop: 12 }}>
        <b>Утвердить конфигурацию для будущего профиля</b> <span className="muted">(только запись; production не меняется; нужна хотя бы одна ручная оценка)</span>
        <div className="row"><select value={tier.key} onChange={(x) => setTier({ ...tier, key: x.target.value })}><option value="">конфигурация…</option>
          {s.configs.map((c: any) => <option key={c.key} value={c.key}>{c.label}</option>)}</select>
          <select value={tier.tier} onChange={(x) => setTier({ ...tier, tier: x.target.value })}>{["economy", "balanced", "premium"].map((t) => <option key={t}>{t}</option>)}</select>
          <input placeholder="жанр" value={tier.genre} onChange={(x) => setTier({ ...tier, genre: x.target.value })} />
          <input placeholder="заметка" value={tier.note} onChange={(x) => setTier({ ...tier, note: x.target.value })} />
          <button disabled={!tier.key} onClick={() => act(`/api/lab/experiments/${id}/approvals`, { config_key: tier.key, tier: tier.tier, genre: tier.genre || null, note: tier.note || null })}>Записать утверждение</button></div></div>}

      <h2>Сравнение рядом с оригиналом</h2>
      <div className="row">{s.samples.map((x: any) => <button key={x.key} className={smp === x.key ? "primary" : ""} onClick={() => setSample(x.key)}>{x.title}</button>)}</div>
      <div className="muted" style={{ margin: "6px 0" }}>Подсветка: <mark style={{ background: "#fde68a" }}>имя под Identity Lock</mark> <mark style={{ background: "#dbeafe" }}>термин глоссария</mark> · ячейки: <span style={{ background: "#fee4e2" }}>пропуск / не переведено / обрезано</span> <span style={{ background: "#fde68a" }}>нарушение Identity Lock</span> <span style={{ background: "#fef0c7" }}>термин</span> <span style={{ background: "#e0e7ff" }}>возможное добавление</span></div>
      {src && <div className="scroll"><table><thead><tr><th style={{ minWidth: 260 }}>оригинал</th>{rs.map((r) => <th key={r.id} style={{ minWidth: 240 }}>
        {r.blind_label}{r.repeat > 1 ? ` · ${r.repeat}` : ""} {!runs.data.blind && <div className="muted">{r.config_key}</div>}
        <div className="muted">качество {r.quality ?? "—"} ({r.evidence}) · крит. {r.critical_count}</div>
        <button onClick={() => setReviewing(reviewing === r.id ? null : r.id)} disabled={r.status !== "done"}>оценить</button></th>)}</tr></thead>
        <tbody>{src.segments.filter((g: any) => g.text.trim()).map((g: any) => <tr key={g.id}><td className="zh"><span className="mono muted">{g.id}</span> {mark(g.text)}</td>
          {rs.map((r) => {
            const f = (r.auto_checks || []).filter((x: any) => x.block_id === g.id);
            const jc = (r.judge_scores || []).flatMap((j: any) => (j.critical || []).filter((c: any) => c.block_id === g.id).map((c: any) => `${j.judge}: ${c.type}`));
            const bg = f.map((x: any) => SEV[x.code]).find(Boolean);
            return <td key={r.id} style={{ background: bg, verticalAlign: "top" }}>
              {r.edited?.[g.id] && r.raw?.[g.id] !== r.final?.[g.id] && <div className="muted" style={{ fontSize: 12 }}>сырой: {r.raw?.[g.id]}</div>}
              <div>{r.final?.[g.id] ?? <span className="err">—</span>}</div>
              {f.map((x: any, i: number) => <span key={i} className="badge" style={{ marginRight: 4 }}>{FINDING_RU[x.code] || x.code}</span>)}
              {jc.map((c: string, i: number) => <div key={i} className="err" style={{ fontSize: 12 }}>{c}</div>)}
            </td>;
          })}</tr>)}</tbody></table></div>}
      {rs.filter((r) => r.id === reviewing).map((r) => <Review key={r.id} run={r} meta={rubric} onSaved={() => { runs.reload(); exp.reload(); }} />)}
      {rs.length > 0 && <><h3>Оценки AI-судей по критериям</h3>
        <table><thead><tr><th>вариант</th><th>судья</th>{Object.keys(CRIT_RU).map((k) => <th key={k}>{CRIT_RU[k]}</th>)}<th>взвешенно</th><th>крит.</th><th>стоимость</th></tr></thead>
          <tbody>{rs.flatMap((r) => (r.judge_scores || []).map((j: any, i: number) => <tr key={`${r.id}${i}`}><td>{r.blind_label}{r.repeat > 1 ? ` · ${r.repeat}` : ""}</td><td>{j.judge}</td>
            {Object.keys(CRIT_RU).map((k) => <td key={k}>{j.scores?.[k] ?? "—"}</td>)}<td><b>{j.weighted ?? "—"}</b></td><td>{j.critical?.length || 0}</td><td>{usd(j.cost)}</td></tr>))}</tbody></table></>}
    </>
  );
}
