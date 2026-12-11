"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";

// Qivara Core blocks shown inside existing cards. Data is read live from the shared registry (/api/v1/core).

const LOC: Record<string, string> = { none: "нет", planned: "запланирован", in_progress: "в работе", completed: "готов", published: "опубликован" };

export function workTitle(w: any) {
  return w?.title_ru || w?.title_en || w?.title_original || "—";
}

function Progress({ f }: { f: any }) {
  return (
    <span>
      {["en", "ru"].map((l) => {
        const p = f?.progress?.[l] || {};
        return <span key={l} style={{ marginRight: 10 }}>{l.toUpperCase()}: <Badge v={LOC[p.status] || p.status} />
          {p.done !== undefined && <span className="muted"> {p.done}{f?.chapters ? `/${f.chapters}` : ""} гл.</span>}</span>;
      })}
    </span>
  );
}

// Drama card -> literary source (Drama -> Factory)
export function DramaSourceBlock({ dramaId }: { dramaId: string }) {
  const { data, error, reload } = useApi<any>(`/api/v1/core/dramas/${dramaId}/source`);
  const [msg, setMsg] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [ev, setEv] = useState({ adapter: "baidu_baike", url: "", novel_title: "", author: "", text: "" });
  const act = async (fn: () => Promise<any>, ok: string) => {
    setErr(null); setMsg(null);
    try { await fn(); setMsg(ok); reload(); } catch (e) { setErr((e as Error).message); }
  };
  if (!data) return <Err e={error} />;
  return (
    <div className="panel">
      <h2 style={{ marginTop: 0 }}>Литературный первоисточник</h2>
      <div className="muted">Китайское название: {data.chinese_title || "не задано"} · популярность: {data.popularity?.value ?? "нет данных"}
        {data.popularity?.source && ` (${data.popularity.source})`}</div>
      <Err e={err} />{msg && <div className="note">{msg}</div>}
      {data.sources.length === 0 && <div className="note">Первоисточник пока не найден.</div>}
      {data.sources.length > 0 && <table><thead><tr><th>Новелла</th><th>Автор</th><th>Платформа</th><th>Связь</th><th>Factory</th><th>Переводы</th><th></th></tr></thead>
        <tbody>{data.sources.map((s: any) => (
          <tr key={s.link.id}>
            <td><b>{s.work.title_original}</b><div className="muted">{s.work.title_en} {s.work.title_ru && `· ${s.work.title_ru}`}</div></td>
            <td>{s.work.author || "—"}</td>
            <td>{s.work.origin_platform || "—"}{s.work.original_url && <div><a href={s.work.original_url} target="_blank" rel="noreferrer noopener">оригинал</a></div>}</td>
            <td><Badge v={s.link.status} /> <span className="muted">{Math.round((s.link.confidence || 0) * 100)}% · {s.link.method}</span></td>
            <td>{s.factory.in_factory ? <Link href={`/novels/${s.work.novel_id}`}>в библиотеке</Link>
              : s.factory.candidate ? <span>кандидат <Badge v={s.factory.candidate.review_status} /></span> : "нет"}
              <div className="muted">публикация: {s.work.publication_permission_status} · права: {s.work.translation_rights_status}</div></td>
            <td><Progress f={s.factory} /></td>
            <td>
              {s.can_send_to_factory && <button className="primary" onClick={() => act(() => api(`/api/v1/core/dramas/${dramaId}/send-to-factory`, { body: { work_id: s.work.canonical_work_id } }), "Отправлено в очередь кандидатов Factory (без импорта и платного перевода)")}>Отправить в Factory</button>}
              {s.link.status !== "confirmed" && <button onClick={() => act(() => api(`/api/v1/core/adaptations/links/${s.link.id}/review`, { body: { decision: "confirm" } }), "Связь подтверждена")}>Подтвердить</button>}
              {s.link.status !== "rejected" && <button onClick={() => act(() => api(`/api/v1/core/adaptations/links/${s.link.id}/review`, { body: { decision: "reject" } }), "Связь отклонена")}>Отклонить</button>}
            </td>
          </tr>))}</tbody></table>}
      <div className="row" style={{ marginTop: 8 }}>
        <button onClick={() => act(() => api(`/api/v1/core/dramas/${dramaId}/rematch`, { body: {} }), "Повторный поиск поставлен в очередь")}>Искать первоисточник заново</button>
        {data.last_jobs?.[0] && <span className="muted">последний поиск: {data.last_jobs[0].status}{data.last_jobs[0].error && ` · ${data.last_jobs[0].error}`}</span>}
      </div>
      <details style={{ marginTop: 8 }}><summary>Добавить доказательство вручную (Baidu Baike, Douban, MDL, JJWXC, Qidian, платформы)</summary>
        <div className="note">Эти каталоги не разрешают автоматический сбор. Вставьте ссылку и строки о первоисточнике (原著 / 改编自) или заполните название и автора.</div>
        <div className="form-grid">
          <div><label>Источник</label><select value={ev.adapter} onChange={(e) => setEv({ ...ev, adapter: e.target.value })}>
            {["baidu_baike", "douban", "mydramalist", "novelupdates", "jjwxc", "qidian", "official_platform", "manual"].map((a) => <option key={a}>{a}</option>)}</select></div>
          <div><label>Ссылка</label><input value={ev.url} onChange={(e) => setEv({ ...ev, url: e.target.value })} /></div>
          <div><label>Название новеллы</label><input value={ev.novel_title} onChange={(e) => setEv({ ...ev, novel_title: e.target.value })} /></div>
          <div><label>Автор</label><input value={ev.author} onChange={(e) => setEv({ ...ev, author: e.target.value })} /></div>
        </div>
        <label>или текст страницы (AI извлечёт только то, что написано)</label>
        <textarea rows={4} style={{ width: "100%" }} value={ev.text} onChange={(e) => setEv({ ...ev, text: e.target.value })} />
        <button className="primary" onClick={() => act(() => api(`/api/v1/core/dramas/${dramaId}/source-evidence`, { body: {
          adapter: ev.adapter, url: ev.url || null, novel_title: ev.novel_title || null, author: ev.author || null, text: ev.text || null } }), "Доказательство сохранено, сопоставление пересчитано")}>Сохранить</button>
      </details>
    </div>
  );
}

// Factory novel card -> adaptations (Factory -> Drama)
export function NovelAdaptationsBlock({ novelId }: { novelId: string }) {
  const { data, error, reload } = useApi<any>(`/api/v1/core/novels/${novelId}/adaptations`);
  const [err, setErr] = useState<string | null>(null);
  if (!data) return <Err e={error} />;
  if (!data.work) return null;
  const wid = data.work.canonical_work_id;
  const act = async (fn: () => Promise<any>) => { setErr(null); try { await fn(); reload(); } catch (e) { setErr((e as Error).message); } };
  return (
    <div className="panel">
      <h2 style={{ marginTop: 0 }}>Экранизации</h2>
      <div className="muted">canonical_work_id {wid} · приоритет перевода: {data.work.priority_score ?? "нет данных"} · ближайшая премьера: {data.next_premiere || "—"}</div>
      <Err e={err} />
      {data.adaptations.length === 0 && data.missing_dramas.length === 0 && <div className="note">Экранизации не найдены.</div>}
      <div className="row" style={{ flexWrap: "wrap", gap: 12, marginTop: 8 }}>
        {data.adaptations.map((a: any) => (
          <div key={a.link.id} style={{ width: 170 }}>
            {a.drama?.poster_url ? <img src={a.drama.poster_url} alt="" style={{ width: 160, borderRadius: 6 }} /> : <div className="muted" style={{ height: 60 }}>нет постера</div>}
            <div><b>{a.drama ? (a.drama.title_ru || a.drama.title_en || a.drama.title_original) : (a.announcement?.title_ru || a.announcement?.title_zh)}</b></div>
            <div className="muted">{a.link.adaptation_type} · {a.drama?.year ?? a.announcement?.premiere_date ?? "—"} · {a.drama?.status || a.announcement?.premiere_status}</div>
            <div className="muted">популярность: {a.drama?.popularity ?? "нет данных"}</div>
            <div><Badge v={a.link.status} /> {a.in_drama_catalog ? <Link href={a.admin_url}>в каталоге Drama</Link> : <span className="muted">нет в каталоге</span>}</div>
            {a.link.status !== "confirmed" && <button onClick={() => act(() => api(`/api/v1/core/adaptations/links/${a.link.id}/review`, { body: { decision: "confirm" } }))}>Подтвердить</button>}
          </div>))}
      </div>
      {data.missing_dramas.length > 0 && <>
        <h3>Нет в каталоге Drama</h3>
        <table><tbody>{data.missing_dramas.map((c: any) => (
          <tr key={c.id}><td>{c.title_zh} <span className="muted">{c.title_en}</span></td><td>{c.adaptation_type}</td><td><Badge v={c.release_status} /> {c.premiere_date}</td><td><Badge v={c.status} /></td>
            <td>{c.status === "new" && <button onClick={() => act(() => api(`/api/v1/core/adaptations/import-candidates/${c.id}/import`, { body: {} }))}>Импортировать в Drama</button>}</td></tr>))}</tbody></table></>}
      <div className="row" style={{ marginTop: 8 }}>
        <button onClick={() => act(() => api(`/api/v1/core/works/${wid}/rematch`, { body: {} }))}>Искать экранизации заново</button>
      </div>
    </div>
  );
}

export function OpportunitiesTable({ rows }: { rows: any[] | null }) {
  return (
    <>
      <div className="note">Drama-Driven Novel Discovery: новеллы, которые стоит подготовить первыми из-за спроса на их экранизации. Платный перевод отсюда не запускается.</div>
      <table><thead><tr><th>Новелла</th><th>Приоритет</th><th>Почему</th><th>Нет перевода</th><th>Factory</th><th>Права</th></tr></thead>
        <tbody>{rows?.map((r: any) => <tr key={r.work.canonical_work_id}>
          <td>{r.work.title_original}<div className="muted">{r.work.author}</div></td>
          <td><b>{r.work.priority_score ?? "—"}</b><div className="muted">покрытие {r.priority?.coverage ?? "—"}</div></td>
          <td className="muted">{Object.entries(r.priority?.components || {}).filter(([, c]: any) => c.value !== null)
            .map(([k, c]: any) => <div key={k}>{k}: {c.value} × {c.weight} {c.evidence?.[0] && `(${c.evidence[0]})`}</div>)}</td>
          <td>{r.missing_locales.join(", ").toUpperCase()}</td>
          <td>{r.work.novel_id ? <Link href={`/novels/${r.work.novel_id}`}>в библиотеке</Link> : r.work.candidate_id ? "кандидат" : "нет"}</td>
          <td>{r.rights} / {r.publication_permission}</td>
        </tr>)}</tbody></table>
    </>
  );
}

