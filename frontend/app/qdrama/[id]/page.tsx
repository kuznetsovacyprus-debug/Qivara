"use client";
import { use, useState } from "react";
import { DramaSourceBlock } from "@/components/AdaptationBlocks";
import { Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";

// Drama card: titles used for search (original Chinese + every EN/RU variant), episode links for providers
// without a search API (Rutube, VK Video), stored sources and the "where to watch" fallback.
export default function QDramaCard({ params }: { params: Promise<{ id: string }> }) {
  const { id } = use(params);
  const { data: d, error, reload } = useApi<any>(`/api/v1/drama/dramas/${id}`);
  const watch = useApi<any>(`/api/v1/drama/dramas/${id}/watch`);
  const [titles, setTitles] = useState<any>(null);
  const [link, setLink] = useState({ provider: "rutube", episode: "1", url: "" });
  const [err, setErr] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  if (!d) return <Err e={error} />;
  const tf = titles ?? { title_original: d.title_original || "", title_en: d.title_en || "", title_ru: d.title_ru || "",
                         alt_titles: (d.alt_titles || []).join("\n") };

  const saveTitles = async () => {
    setErr(null); setMsg(null);
    const alt = tf.alt_titles.split("\n").map((s: string) => s.trim()).filter(Boolean);
    try {
      await api(`/api/v1/drama/dramas/${id}`, { method: "PATCH", body: {
        title_original: tf.title_original || null, title_en: tf.title_en || null, title_ru: tf.title_ru || null, alt_titles: alt } });
      setTitles(null); setMsg("Названия сохранены"); reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const saveLink = async (remove = false) => {
    setErr(null); setMsg(null);
    try {
      await api(`/api/v1/drama/dramas/${id}/manual-links`, { method: "PUT",
        body: { provider: link.provider, links: { [link.episode]: remove ? null : link.url } } });
      setLink({ ...link, url: "", episode: String(Number(link.episode) + 1) });
      setMsg("Ссылка сохранена: проверится при следующем прогоне тестера"); reload();
    } catch (e) { setErr((e as Error).message); }
  };
  const manual = Object.entries(d.external_ids || {}).filter(([k]) => k === "rutube" || k === "vk");

  return (
    <>
      <h1>{d.title_ru || d.title_en || d.title_original}</h1>
      <div className="muted">TMDB {d.tmdb_id ?? "—"} · серий {d.episode_count ?? "—"} · {d.year ?? "—"}</div>
      <Err e={err} />{msg && <div className="note">{msg}</div>}
      <div className="cols2">
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>Названия для поиска</h2>
          <div className="note">Поиск идёт сначала по оригинальному названию, затем по английскому, русскому и всем вариантам ниже.</div>
          <div className="form-grid">
            {[["title_original", "Оригинал (китайский)"], ["title_en", "English"], ["title_ru", "Русский"]].map(([k, l]) =>
              <div key={k}><label>{l}</label><input value={tf[k]} onChange={(e) => setTitles({ ...tf, [k]: e.target.value })} /></div>)}
          </div>
          <label>Другие варианты перевода (по одному в строке)</label>
          <textarea rows={6} style={{ width: "100%" }} value={tf.alt_titles} onChange={(e) => setTitles({ ...tf, alt_titles: e.target.value })} />
          <button className="primary" onClick={saveTitles}>Сохранить названия</button>
        </div>
        <div className="panel">
          <h2 style={{ marginTop: 0 }}>Ссылки на серии (Rutube, VK Видео)</h2>
          <div className="note">Только официальные каналы правообладателей. Ссылка вида https://rutube.ru/video/… или https://vkvideo.ru/video-…</div>
          <div className="form-grid">
            <div><label>Площадка</label><select value={link.provider} onChange={(e) => setLink({ ...link, provider: e.target.value })}><option value="rutube">Rutube</option><option value="vk">VK Видео</option></select></div>
            <div><label>Серия</label><input value={link.episode} onChange={(e) => setLink({ ...link, episode: e.target.value })} /></div>
          </div>
          <label>Ссылка</label><input style={{ width: "100%" }} value={link.url} onChange={(e) => setLink({ ...link, url: e.target.value })} />
          <div className="row" style={{ marginTop: 8 }}>
            <button className="primary" onClick={() => saveLink(false)} disabled={!link.url}>Добавить</button>
            <button onClick={() => saveLink(true)}>Убрать серию {link.episode}</button>
          </div>
          {manual.map(([p, eps]: any) => <div key={p} className="muted">{p}: серии {Object.keys(eps).sort((a, b) => +a - +b).join(", ") || "—"}</div>)}
        </div>
      </div>
      <DramaSourceBlock dramaId={id} />
      <h2>Серии в плеере</h2>
      <table><thead><tr><th>#</th><th>источники</th></tr></thead>
        <tbody>{d.episodes?.map((e: any) => <tr key={e.id}><td>{e.number}</td>
          <td>{e.sources.map((s: any) => <div key={s.id}>{s.provider} · {s.health} · <a href={s.embed_url} target="_blank" rel="noreferrer">{s.embed_url}</a>
            {s.region_rules?.allowed && <span className="muted"> · только {s.region_rules.allowed.join(", ")}</span>}
            {s.region_rules?.blocked && <span className="muted"> · закрыто в {s.region_rules.blocked.join(", ")}</span>}</div>)}</td></tr>)}</tbody></table>
      <h2>Где смотреть {watch.data?.playable_on_site ? "(есть плеер на сайте, блок будет скрыт)" : "(плеера нет, блок показывается)"}</h2>
      {watch.data?.official?.length > 0 && <>
        <div className="muted">Официально доступно (данные JustWatch):</div>
        <ul>{watch.data.official.map((o: any, i: number) => <li key={i}><a href={o.url} target="_blank" rel="noreferrer">{o.provider}</a> · {o.region} · {o.type}</li>)}</ul></>}
      <div className="muted">Поискать на сервисах (наличие не гарантировано):</div>
      <ul>{watch.data?.search?.map((s: any) => <li key={s.service}><a href={s.url} target="_blank" rel="noreferrer">Поискать на {s.name}</a> <span className="muted">«{s.query}»</span></li>)}</ul>
    </>
  );
}
