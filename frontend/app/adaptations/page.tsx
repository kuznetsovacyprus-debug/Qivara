"use client";
import Link from "next/link";
import { useState } from "react";
import { OpportunitiesTable, workTitle } from "@/components/AdaptationBlocks";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";

// Adaptation Management: one shared section for Factory and Drama (Qivara Core registry of links).
const TABS: [string, string][] = [
  ["confirmed", "Confirmed Matches"], ["pending", "Pending Matches"], ["missing_novels", "Missing Novels"],
  ["missing_dramas", "Missing Dramas"], ["upcoming", "Upcoming Adaptations"], ["opportunities", "Translation Opportunities"],
  ["conflicts", "Conflicting Metadata"], ["duplicates", "Duplicate Candidates"], ["failed_jobs", "Failed Discovery Jobs"],
  ["settings", "Matching Settings"],
];

function dramaName(d: any) {
  return d ? (d.title_ru || d.title_en || d.title_original) : "—";
}

export default function Adaptations() {
  const [tab, setTab] = useState("pending");
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);
  const rows = useApi<any[]>(tab === "settings" ? null : `/api/v1/core/adaptations?tab=${tab}`, [tab]);
  const counts = useApi<any>(`/api/v1/core/adaptations/counts`);
  const act = async (fn: () => Promise<any>, ok = "Готово") => {
    setErr(null); setMsg(null);
    try { await fn(); setMsg(ok); rows.reload(); counts.reload(); } catch (e) { setErr((e as Error).message); }
  };
  const review = (id: string, decision: string) => act(() => api(`/api/v1/core/adaptations/links/${id}/review`, { body: { decision } }));

  return (
    <>
      <h1>Adaptation Management</h1>
      <div className="note">Общий реестр связей «новелла ↔ экранизация» для Factory и Drama. Автоматически подтверждаются только связи с достаточными доказательствами (внешний ID или прямое указание источника с совпадением названия и автора). Подтверждение связи не даёт прав на перевод и публикацию.</div>
      <div className="row" style={{ flexWrap: "wrap", gap: 6, margin: "10px 0" }}>
        {TABS.map(([k, l]) => <button key={k} className={tab === k ? "primary" : ""} onClick={() => setTab(k)}>{l}{counts.data?.[k] !== undefined ? ` (${counts.data[k]})` : ""}</button>)}
      </div>
      <div className="row">
        <button onClick={() => act(() => api("/api/v1/core/adaptations/bulk-match", { body: { scope: "all", use_sources: true } }), "Массовое сопоставление каталогов поставлено в очередь")}>Сопоставить весь каталог</button>
        <button onClick={() => act(() => api("/api/v1/core/adaptations/bulk-match", { body: { scope: "all", use_sources: false } }), "Сопоставление по реестру (без внешних запросов) поставлено в очередь")}>Только по реестру (бесплатно)</button>
        <button onClick={() => act(() => api("/api/v1/core/adaptations/priority/recompute", { body: {} }), "Приоритеты пересчитаны")}>Пересчитать приоритеты</button>
      </div>
      <Err e={err || rows.error} />{msg && <div className="note">{msg}</div>}

      {(tab === "confirmed" || tab === "pending") && <table>
        <thead><tr><th>Новелла</th><th>Экранизация</th><th>Тип</th><th>Уверенность</th><th>Признаки</th><th>Проверено</th><th></th></tr></thead>
        <tbody>{rows.data?.map((r: any) => <tr key={r.link.id}>
          <td>{r.work?.title_original}<div className="muted">{r.work?.author}</div></td>
          <td>{r.drama ? <Link href={`/qdrama/${r.drama.id}`}>{dramaName(r.drama)}</Link> : <span>{r.announcement?.title_ru || r.announcement?.title_zh} <span className="muted">(анонс)</span></span>}</td>
          <td>{r.link.adaptation_type}</td>
          <td><Badge v={r.link.status} /> {Math.round((r.link.confidence || 0) * 100)}%</td>
          <td className="muted">{Object.entries(r.link.signals || {}).map(([k, v]) => `${k} ${v}`).join(", ")}
            <details><summary>доказательства ({r.link.evidence?.length || 0})</summary>
              {r.link.evidence?.map((e: any, i: number) => <div key={i}>{e.kind} · {e.adapter || ""} {e.url && <a href={e.url} target="_blank" rel="noreferrer noopener">ссылка</a>} {e.quote && `«${e.quote}»`}</div>)}
              <div>история: {r.link.history?.map((h: any) => `${h.from || "—"}→${h.to} (${h.by})`).join("; ")}</div></details></td>
          <td>{fmtDate(r.link.checked_at)}</td>
          <td>{r.link.status !== "confirmed" && <button className="primary" onClick={() => review(r.link.id, "confirm")}>Подтвердить</button>}
            {r.link.status !== "rejected" && <button onClick={() => review(r.link.id, "reject")}>Отклонить</button>}</td>
        </tr>)}</tbody></table>}

      {tab === "missing_novels" && <table>
        <thead><tr><th>Экранизация</th><th>Первоисточник</th><th>Factory</th><th></th></tr></thead>
        <tbody>{rows.data?.map((r: any, i: number) => <tr key={i}>
          <td>{r.drama ? <Link href={`/qdrama/${r.drama.id}`}>{dramaName(r.drama)}</Link> : "—"}</td>
          <td>{r.source_unknown ? <span className="muted">не найден</span> : <>{r.work.title_original} <span className="muted">{r.work.author}</span> <Badge v={r.link?.status} /></>}</td>
          <td>{r.work?.candidate_id ? "кандидат" : r.source_unknown ? "" : "нет"}</td>
          <td>{r.work && !r.work.candidate_id && !r.work.novel_id && <button className="primary" onClick={() => act(() => api(`/api/v1/core/works/${r.work.canonical_work_id}/send-to-factory`, { body: {} }), "Отправлено в Factory")}>Отправить в Factory</button>}
            {r.drama && <button onClick={() => act(() => api(`/api/v1/core/dramas/${r.drama.id}/rematch`, { body: {} }), "Поиск поставлен в очередь")}>Искать снова</button>}</td>
        </tr>)}</tbody></table>}

      {(tab === "missing_dramas" || tab === "upcoming") && <table>
        <thead><tr><th>Экранизация</th><th>Тип</th><th>Статус выхода</th><th>Премьера</th><th>Статус</th><th></th></tr></thead>
        <tbody>{rows.data?.map((c: any, i: number) => {
          const cand = c.kind === "link" ? null : c;
          return <tr key={i}>
            <td>{cand ? <>{cand.title_zh} <span className="muted">{cand.title_en}</span></> : <>{dramaName(c.drama)} <span className="muted">{workTitle(c.work)}</span></>}</td>
            <td>{cand?.adaptation_type || c.link?.adaptation_type}</td>
            <td><Badge v={cand?.release_status || c.link?.release_status} /></td>
            <td>{cand?.premiere_date || c.link?.premiere_date || "—"}</td>
            <td><Badge v={cand?.status || c.link?.status} /></td>
            <td>{cand && ["new", "tracking"].includes(cand.status) && <>
              <button className="primary" onClick={() => act(() => api(`/api/v1/core/adaptations/import-candidates/${cand.id}/import`, { body: {} }), "Импортировано в каталог Drama (не опубликовано)")}>Импортировать</button>
              <button onClick={() => act(() => api(`/api/v1/core/adaptations/import-candidates/${cand.id}/reject`, { body: {} }))}>Отклонить</button></>}</td>
          </tr>;
        })}</tbody></table>}

      {tab === "opportunities" && <OpportunitiesTable rows={rows.data} />}

      {tab === "conflicts" && <table><tbody>{rows.data?.map((r: any, i: number) => <tr key={i}>
        <td>{r.link ? <>связь {r.work?.title_original} ↔ {dramaName(r.drama)} <Badge v="conflict" /></> : <>{r.work.title_original}</>}</td>
        <td>{r.link ? r.link.evidence?.filter((e: any) => e.kind === "author_contradiction").map((e: any) => `${e.adapter}: ${e.author}`).join("; ")
          : r.metadata_conflicts?.map((c: any, j: number) => <div key={j}>{c.field}: «{String(c.existing)}» / «{String(c.observed)}» ({c.source})
            <button onClick={() => act(() => api(`/api/v1/core/works/${r.work.canonical_work_id}/conflicts/resolve`, { body: { index: c.index, keep: "existing" } }))}>оставить</button>
            <button onClick={() => act(() => api(`/api/v1/core/works/${r.work.canonical_work_id}/conflicts/resolve`, { body: { index: c.index, keep: "observed" } }))}>заменить</button></div>)}</td>
        <td>{r.link && <><button onClick={() => review(r.link.id, "confirm")}>Подтвердить</button><button onClick={() => review(r.link.id, "reject")}>Отклонить</button></>}</td>
      </tr>)}</tbody></table>}

      {tab === "duplicates" && <table><tbody>{rows.data?.map((g: any) => <tr key={g.title_key}>
        <td>{g.title_key} {g.homonym && <Badge v="разные авторы" />}</td>
        <td>{g.works.map((w: any) => <div key={w.id}>{w.title} <span className="muted">{w.id}{w.novel_id && " · в библиотеке"}</span>
          {!g.homonym && g.works[0].id !== w.id && <button onClick={() => act(() => api(`/api/v1/core/works/${w.id}/merge`, { body: { into: g.works[0].id } }), "Объединено")}>объединить с первым</button>}</div>)}</td>
      </tr>)}</tbody></table>}

      {tab === "failed_jobs" && <table><thead><tr><th>Задача</th><th>Статус</th><th>Попытки</th><th>Ошибка</th><th></th></tr></thead>
        <tbody>{rows.data?.map((j: any) => <tr key={j.id}><td><Link href={`/jobs/${j.id}`}>{j.job_type}</Link></td><td><Badge v={j.status} /></td><td>{j.attempts}</td><td className="muted">{j.error}</td>
          <td><button onClick={() => act(() => api(`/api/v1/core/adaptations/jobs/${j.id}/retry`, { body: {} }), "Перезапущено")}>Повторить</button></td></tr>)}</tbody></table>}

      {tab === "settings" && <MatchingSettings />}
    </>
  );
}

function MatchingSettings() {
  const { data, error, reload } = useApi<any>("/api/v1/core/adaptations/settings");
  const stats = useApi<any>("/api/v1/core/adaptations/stats?days=30");
  const [draft, setDraft] = useState<string | null>(null);
  const [err, setErr] = useState<string | null>(null);
  if (!data) return <Err e={error} />;
  const text = draft ?? JSON.stringify(data.settings, null, 2);
  const save = async () => {
    setErr(null);
    try { await api("/api/v1/core/adaptations/settings", { method: "PUT", body: JSON.parse(text) }); setDraft(null); reload(); }
    catch (e) { setErr((e as Error).message); }
  };
  const s = stats.data;
  return (
    <div className="cols2">
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>Настройки (только администратор)</h2>
        <Err e={err} />
        <textarea rows={30} style={{ width: "100%", fontFamily: "monospace" }} value={text} onChange={(e) => setDraft(e.target.value)} />
        <button className="primary" onClick={save}>Сохранить</button>
      </div>
      <div className="panel">
        <h2 style={{ marginTop: 0 }}>Источники метаданных</h2>
        <table><tbody>{data.adapters.map((a: any) => <tr key={a.name}><td>{a.title}</td><td><Badge v={a.access} /></td>
          <td>{a.enabled ? "включён" : "выключен"}{a.key_env && !a.configured && <span className="muted"> · нет ключа {a.key_env}</span>}</td><td className="muted">{a.notes}</td></tr>)}</tbody></table>
        <h2>Расходы за 30 дней</h2>
        {s && <table><tbody>
          <tr><td>Поисковые запросы</td><td>{s.search_queries} (из кеша {s.cache_hits})</td></tr>
          <tr><td>AI-вызовы</td><td>{s.ai_calls}</td></tr>
          <tr><td>Стоимость</td><td>{s.cost}</td></tr>
          <tr><td>Стоимость одного совпадения</td><td>{s.cost_per_confirmed_match ?? "—"}</td></tr>
          <tr><td>Автоподтверждено</td><td>{s.auto_confirmed} ({s.auto_confirm_rate !== null ? Math.round(s.auto_confirm_rate * 100) + "%" : "—"}), вручную {s.manually_confirmed}</td></tr>
          <tr><td>Ошибки</td><td>{s.errors}</td></tr>
          <tr><td>Лимиты</td><td className="muted">{JSON.stringify(s.limits)}</td></tr>
        </tbody></table>}
      </div>
    </div>
  );
}
