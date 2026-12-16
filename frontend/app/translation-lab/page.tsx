"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { KIND_RU, usd } from "@/lib/lab";

type Cfg = { key: string; kind: string; translator_id: string; editor_id: string; chunk_tokens: string;
  use_glossary: boolean; use_context: boolean; use_identity_lock: boolean };
const blank = (i: number): Cfg => ({ key: `c${i}`, kind: "machine_translation", translator_id: "", editor_id: "", chunk_tokens: "",
  use_glossary: true, use_context: true, use_identity_lock: true });

function Datasets({ ds, reload }: { ds: any[] | null; reload: () => void }) {
  const [title, setTitle] = useState(""); const [text, setText] = useState(""); const [genre, setGenre] = useState("");
  const [chapter, setChapter] = useState(""); const [err, setErr] = useState<string | null>(null);
  const meta = useApi<any>("/api/lab/meta");
  const upload = async () => {
    setErr(null);
    try { await api("/api/lab/datasets/text", { body: { title, text, genre: genre || null } }); setTitle(""); setText(""); reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  const fromChapter = async () => {
    setErr(null);
    try { await api("/api/lab/datasets/chapter", { body: { chapter_id: chapter, genre: genre || null } }); setChapter(""); reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  const file = (f?: File) => { if (f) { f.text().then(setText); if (!title) setTitle(f.name.replace(/\.[^.]+$/, "")); } };
  return (
    <div className="panel">
      <h2>Датасеты</h2>
      <div className="muted">Датасет неизменяем: новое содержимое под тем же ключом становится следующей версией. Эксперимент ссылается на точную версию.</div>
      <table><thead><tr><th>датасет</th><th>версия</th><th>источник</th><th>образцы</th><th>иероглифов</th><th>создан</th></tr></thead>
        <tbody>{ds?.map((d) => <tr key={d.id}><td><b>{d.title}</b><div className="mono muted">{d.key}</div></td><td>v{d.version}</td>
          <td><Badge v={d.origin} /></td>
          <td className="muted" style={{ maxWidth: 520 }}>{d.samples.map((s: any) => `${s.title}${s.genre ? ` · ${s.genre}` : ""}`).join("; ")}</td>
          <td>{d.han}</td><td className="muted">{fmtDate(d.created_at)}</td></tr>)}</tbody></table>
      <h3>Добавить свой китайский текст или главу каталога</h3>
      <div className="form-grid">
        <input placeholder="Название" value={title} onChange={(e) => setTitle(e.target.value)} />
        <select value={genre} onChange={(e) => setGenre(e.target.value)}><option value="">жанр (необязательно)</option>
          {meta.data?.genres.map((g: string) => <option key={g} value={g}>{g}</option>)}</select>
        <input type="file" accept=".txt,.md" onChange={(e) => file(e.target.files?.[0])} />
      </div>
      <textarea rows={5} style={{ width: "100%", marginTop: 8 }} placeholder="Китайский текст; абзацы разделяются переносом строки" value={text} onChange={(e) => setText(e.target.value)} />
      <div className="row"><button className="primary" disabled={!title || !text} onClick={upload}>Сохранить как датасет</button>
        <span className="muted">или</span>
        <input placeholder="ID главы из каталога" value={chapter} onChange={(e) => setChapter(e.target.value)} style={{ width: 320 }} />
        <button disabled={!chapter} onClick={fromChapter}>Взять главу (только чтение)</button></div>
      <Err e={err} />
    </div>
  );
}

function NewExperiment({ ds, onCreated }: { ds: any[] | null; onCreated: (id: string) => void }) {
  const models = useApi<any[]>("/api/ai/models");
  const [lang, setLang] = useState("ru"); const [dataset, setDataset] = useState("");
  const [samples, setSamples] = useState<string[]>([]); const [cfgs, setCfgs] = useState<Cfg[]>([blank(1)]);
  const [judges, setJudges] = useState<string[]>([]); const [repeats, setRepeats] = useState(1);
  const [blind, setBlind] = useState(true); const [budget, setBudget] = useState(""); const [title, setTitle] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const d = ds?.find((x) => x.id === dataset);
  const mt = (models.data || []).filter((m) => m.model_type === "machine_translation");
  const llm = (models.data || []).filter((m) => m.model_type !== "machine_translation" && m.model_type !== "embedding" && m.model_type !== "image_generation");
  const set = (i: number, k: keyof Cfg, v: any) => setCfgs(cfgs.map((c, j) => (j === i ? { ...c, [k]: v } : c)));
  const submit = async () => {
    setErr(null);
    try {
      const r = await api("/api/lab/experiments", { body: {
        title: title || null, target_lang: lang, dataset_id: dataset, sample_keys: samples, repeats, blind, judge_ids: judges,
        max_budget: budget ? Number(budget) : null,
        configs: cfgs.map((c) => ({ ...c, editor_id: c.kind.endsWith("_edit") ? c.editor_id : null, chunk_tokens: c.chunk_tokens ? Number(c.chunk_tokens) : null })),
      } });
      onCreated(r.id);
    } catch (e) { setErr((e as Error).message); }
  };
  return (
    <div className="panel">
      <h2>Новый эксперимент</h2>
      <div className="note">Один язык на эксперимент: CN→RU и CN→EN сравниваются отдельно. После создания показывается прогноз стоимости; запуск только после утверждения. Платные модели требуют максимальный бюджет и подтверждение суммы.</div>
      <div className="form-grid">
        <input placeholder="Название (необязательно)" value={title} onChange={(e) => setTitle(e.target.value)} />
        <select value={lang} onChange={(e) => setLang(e.target.value)}><option value="ru">CN → RU</option><option value="en">CN → EN</option></select>
        <select value={dataset} onChange={(e) => { setDataset(e.target.value); setSamples([]); }}><option value="">датасет…</option>
          {ds?.map((x) => <option key={x.id} value={x.id}>{x.title} v{x.version}</option>)}</select>
        <label>повторы <input type="number" min={1} max={5} value={repeats} onChange={(e) => setRepeats(Number(e.target.value))} style={{ width: 60 }} /></label>
        <label><input type="checkbox" checked={blind} onChange={(e) => setBlind(e.target.checked)} /> слепое сравнение</label>
        <input placeholder="макс. бюджет, USD" value={budget} onChange={(e) => setBudget(e.target.value)} />
      </div>
      {d && <div style={{ marginTop: 8 }}><b>Образцы</b> <span className="muted">(пусто = все)</span>
        <div className="row">{d.samples.map((s: any) => <label key={s.key}><input type="checkbox" checked={samples.includes(s.key)}
          onChange={(e) => setSamples(e.target.checked ? [...samples, s.key] : samples.filter((k) => k !== s.key))} /> {s.title}</label>)}</div></div>}
      <h3>Конфигурации</h3>
      <table><thead><tr><th>ключ</th><th>тип</th><th>переводчик</th><th>редактор</th><th>фрагмент, ток.</th><th>глоссарий</th><th>контекст</th><th>Identity Lock</th><th></th></tr></thead>
        <tbody>{cfgs.map((c, i) => <tr key={i}>
          <td><input value={c.key} onChange={(e) => set(i, "key", e.target.value)} style={{ width: 70 }} /></td>
          <td><select value={c.kind} onChange={(e) => set(i, "kind", e.target.value)}>{Object.entries(KIND_RU).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></td>
          <td><select value={c.translator_id} onChange={(e) => set(i, "translator_id", e.target.value)}><option value="">—</option>
            {(c.kind === "machine_translation" || c.kind === "mt_llm_edit" ? mt : llm).map((m) => <option key={m.id} value={m.id}>{m.model_name}</option>)}</select></td>
          <td>{c.kind.endsWith("_edit") ? <select value={c.editor_id} onChange={(e) => set(i, "editor_id", e.target.value)}><option value="">—</option>
            {llm.map((m) => <option key={m.id} value={m.id}>{m.model_name}</option>)}</select> : <span className="muted">—</span>}</td>
          <td><input value={c.chunk_tokens} placeholder="авто" onChange={(e) => set(i, "chunk_tokens", e.target.value)} style={{ width: 70 }} /></td>
          {(["use_glossary", "use_context", "use_identity_lock"] as const).map((k) => <td key={k}><input type="checkbox" checked={c[k]} onChange={(e) => set(i, k, e.target.checked)} /></td>)}
          <td><button onClick={() => setCfgs(cfgs.filter((_, j) => j !== i))} disabled={cfgs.length < 2}>×</button></td></tr>)}</tbody></table>
      <button onClick={() => setCfgs([...cfgs, blank(cfgs.length + 1)])} disabled={cfgs.length >= 8}>+ конфигурация</button>
      <h3>Независимые AI-судьи</h3>
      <div className="muted">Судья не может переводить или редактировать в этом же эксперименте. Оценка одной модели никогда не единственный критерий: без ручной оценки результат помечается как предварительный.</div>
      <div className="row">{llm.map((m) => <label key={m.id}><input type="checkbox" checked={judges.includes(m.id)}
        onChange={(e) => setJudges(e.target.checked ? [...judges, m.id] : judges.filter((x) => x !== m.id))} /> {m.model_name}</label>)}</div>
      <div className="row" style={{ marginTop: 10 }}><button className="primary" disabled={!dataset} onClick={submit}>Создать и рассчитать прогноз</button></div>
      <Err e={err || models.error} />
    </div>
  );
}

export default function TranslationLab() {
  const ex = useApi<any[]>("/api/lab/experiments");
  const ds = useApi<any[]>("/api/lab/datasets");
  const [tab, setTab] = useState("experiments");
  const [lb, setLb] = useState({ lang: "", genre: "", kind: "" });
  const board = useApi<any>(`/api/lab/leaderboard?lang=${lb.lang}&genre=${lb.genre}&kind=${lb.kind}`, [lb]);
  const approvals = useApi<any[]>("/api/lab/approvals");
  const meta = useApi<any>("/api/lab/meta");
  return (
    <>
      <h1>Translation Lab</h1>
      <div className="note">Лаборатория сравнивает конфигурации перевода на тестовых данных. Ничего не попадает в production автоматически: победителей система не назначает, решение и утверждение — за владельцем, утверждение записывается для будущих профилей Economy / Balanced / Premium и не меняет маршруты. <Link href="/translation-lab/engine">Движок перевода: возможности моделей и задания →</Link></div>
      <div className="row" style={{ marginBottom: 12 }}>
        {[["experiments", "Эксперименты"], ["new", "Новый эксперимент"], ["datasets", "Датасеты"], ["leaderboard", "Рейтинги"], ["approvals", "Утверждения владельца"]].map(([k, v]) =>
          <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>{v}</button>)}
      </div>
      {tab === "experiments" && <div className="panel"><table><thead><tr><th>эксперимент</th><th>язык</th><th>статус</th><th>конфигурации</th><th>повторы</th><th>судьи</th><th>прогноз</th><th>потрачено</th><th>создан</th></tr></thead>
        <tbody>{ex.data?.map((e) => <tr key={e.id}><td><Link href={`/translation-lab/${e.id}`}><b>{e.title}</b></Link>{e.blind && !e.revealed_at && <> <Badge v="blind" /></>}</td>
          <td>CN→{e.target_lang.toUpperCase()}</td><td><Badge v={e.status} />{e.reason && <div className="muted">{e.reason}</div>}</td>
          <td>{e.configs.length}</td><td>{e.repeats}</td><td className="muted">{e.blind && !e.revealed_at ? `${e.judges.length}` : e.judges.join(", ")}</td>
          <td>{usd(e.estimate?.total)}</td><td>{usd(e.spent)}</td><td className="muted">{fmtDate(e.created_at)}</td></tr>)}</tbody></table>
        {!ex.data?.length && <div className="muted">Экспериментов пока нет.</div>}<Err e={ex.error} /></div>}
      {tab === "new" && <NewExperiment ds={ds.data} onCreated={(id) => { window.location.href = `/translation-lab/${id}`; }} />}
      {tab === "datasets" && <Datasets ds={ds.data} reload={ds.reload} />}
      {tab === "leaderboard" && <div className="panel">
        <h2>Рейтинг конфигураций</h2>
        <div className="muted">Отдельно по языкам, жанрам и конфигурациям. Конфигурации с критическими ошибками стоят ниже независимо от среднего балла. «Предварительно» — нет ручной оценки. Слепые эксперименты попадают сюда только после раскрытия.</div>
        <div className="row" style={{ margin: "8px 0" }}>
          <select value={lb.lang} onChange={(e) => setLb({ ...lb, lang: e.target.value })}><option value="">все языки</option><option value="ru">RU</option><option value="en">EN</option></select>
          <select value={lb.genre} onChange={(e) => setLb({ ...lb, genre: e.target.value })}><option value="">все жанры</option>{meta.data?.genres.map((g: string) => <option key={g}>{g}</option>)}</select>
          <select value={lb.kind} onChange={(e) => setLb({ ...lb, kind: e.target.value })}><option value="">все конфигурации</option>{Object.entries(KIND_RU).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select>
        </div>
        <table><thead><tr><th>язык</th><th>жанр</th><th>конфигурация</th><th>переводчик</th><th>редактор</th><th>прогонов</th><th>качество</th><th>крит. ошибки</th><th>ручная оценка</th><th>$ / 1000 иер.</th></tr></thead>
          <tbody>{board.data?.rows.map((r: any, i: number) => <tr key={i}><td>{r.target_lang.toUpperCase()}</td><td>{r.genre || "—"}</td><td>{KIND_RU[r.kind]}</td>
            <td>{r.translator}</td><td>{r.editor || "—"}</td><td>{r.runs}</td><td><b>{r.quality ?? "—"}</b>{r.preliminary && <div className="muted">предварительно</div>}</td>
            <td>{r.critical_errors ? <Badge v="critical" /> : 0} {r.critical_errors || ""}</td><td>{r.human_reviewed}</td><td>{usd(r.per_1000_han)}</td></tr>)}</tbody></table>
        {!board.data?.rows.length && <div className="muted">Нет завершённых и раскрытых экспериментов.</div>}
      </div>}
      {tab === "approvals" && <div className="panel"><h2>Утверждения владельца</h2>
        <div className="muted">Запись для будущих профилей. Production не меняется.</div>
        <table><thead><tr><th>уровень</th><th>язык</th><th>жанр</th><th>конфигурация</th><th>утвердил</th><th>когда</th><th>заметка</th></tr></thead>
          <tbody>{approvals.data?.map((a) => <tr key={a.id}><td><Badge v={a.tier} /></td><td>{a.target_lang.toUpperCase()}</td><td>{a.genre || "—"}</td>
            <td><Link href={`/translation-lab/${a.experiment_id}`}>{a.label}</Link></td><td>{a.approved_by}</td><td className="muted">{fmtDate(a.created_at)}</td><td>{a.note}</td></tr>)}</tbody></table></div>}
    </>
  );
}
