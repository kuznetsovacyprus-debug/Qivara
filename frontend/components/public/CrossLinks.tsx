"use client";
// Public site blocks (Qivara Core). Framework-light React components for the reader/viewer site; they read the
// public API and render nothing when there is nothing confirmed to show. Links are only rendered when the API
// returns them (published translation / published drama), so a block never contains a dead link.
import { useEffect, useState } from "react";

type Lang = "ru" | "en";
const T = {
  ru: { based: "По мотивам новеллы", read: "Читать новеллу", soon: "Скоро", notify: "Сообщить о выходе", watch: "Смотреть экранизацию",
        watchBtn: "Смотреть дораму", langs: "Языки", done: "Подписка оформлена", email: "Email" },
  en: { based: "Based on the Original Novel", read: "Read the Novel", soon: "Coming Soon", notify: "Notify me", watch: "Watch the Adaptation",
        watchBtn: "Watch Drama", langs: "Languages", done: "You will be notified", email: "Email" },
};

function useJson<T>(url: string) {
  const [data, setData] = useState<T | null>(null);
  useEffect(() => { fetch(url).then((r) => (r.ok ? r.json() : null)).then(setData).catch(() => setData(null)); }, [url]);
  return data;
}

export function BasedOnTheOriginalNovel({ dramaId, lang = "en", apiBase = "" }: { dramaId: string; lang?: Lang; apiBase?: string }) {
  const data = useJson<any>(`${apiBase}/api/v1/public/dramas/${dramaId}/original-novel?lang=${lang}`);
  const [email, setEmail] = useState("");
  const [sent, setSent] = useState<string | null>(null);
  const block = data?.block;
  if (!block) return null;
  const t = T[lang];
  return (
    <section className="qv-based-on-novel">
      <h2>{t.based}</h2>
      {block.novels.map((n: any) => (
        <article key={n.canonical_work_id} className="qv-novel">
          {n.cover_url && <img src={n.cover_url} alt="" width={120} />}
          <div>
            <h3>{n.title}</h3>
            {n.title_original && n.title_original !== n.title && <div className="qv-muted">{n.title_original}</div>}
            {n.author && <div>{n.author}</div>}
            {n.description && <p>{n.description}</p>}
            {n.languages.length > 0 && <div className="qv-muted">{t.langs}: {n.languages.join(", ").toUpperCase()}</div>}
            {n.read_url ? <a className="qv-button" href={n.read_url}>{t.read}</a>
              : n.status === "coming_soon" && <div>
                <strong>{t.soon}</strong>
                {n.can_subscribe && (sent === n.canonical_work_id ? <div>{t.done}</div> : <form onSubmit={async (e) => {
                  e.preventDefault();
                  const r = await fetch(`${apiBase}/api/v1/public/novels/${n.canonical_work_id}/subscribe`, {
                    method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ locale: lang, contact: email }) });
                  if (r.ok) setSent(n.canonical_work_id);
                }}><input type="email" required placeholder={t.email} value={email} onChange={(e) => setEmail(e.target.value)} /> <button>{t.notify}</button></form>)}
              </div>}
          </div>
        </article>))}
    </section>
  );
}

export function WatchTheAdaptation({ novelKey, lang = "en", apiBase = "" }: { novelKey: string; lang?: Lang; apiBase?: string }) {
  const data = useJson<any>(`${apiBase}/api/v1/public/novels/${novelKey}/adaptations?lang=${lang}`);
  const block = data?.block;
  if (!block) return null;
  const t = T[lang];
  return (
    <section className="qv-watch-adaptation">
      <h2>{t.watch}</h2>
      <div className="qv-row">
        {block.adaptations.map((a: any, i: number) => (
          <article key={a.drama_id || i} className="qv-drama">
            {a.poster_url && <img src={a.poster_url} alt="" width={140} />}
            <h3>{a.title}</h3>
            <div className="qv-muted">{a.year ?? ""} · {a.release_status}</div>
            {a.watch_url && <a className="qv-button" href={a.watch_url} onClick={() => {
              if (a.drama_id) fetch(`${apiBase}/api/v1/public/dramas/${a.drama_id}/signal`, { method: "POST",
                headers: { "content-type": "application/json" }, body: JSON.stringify({ kind: "view" }) }).catch(() => {});
            }}>{t.watchBtn}</a>}
          </article>))}
      </div>
    </section>
  );
}
