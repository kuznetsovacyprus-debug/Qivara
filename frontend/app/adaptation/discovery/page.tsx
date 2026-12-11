"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

const SECTIONS: [string, string][] = [
  ["currently_airing", "Currently Airing"], ["upcoming_premieres", "Upcoming Premieres"], ["trending", "Trending Dramas"],
  ["recent_releases", "Recent Releases"], ["classic_hits", "Classic Hits"], ["short_dramas", "Short Dramas"],
  ["announced", "Announced Adaptations"], ["missing_novels", "Missing Novels"], ["missing_translations", "Missing Translations"],
];

export default function DramaDiscovery() {
  const { t } = useT();
  const [s, setS] = useState("currently_airing");
  const { data: counts } = useApi<any>("/api/v1/adaptation/sections");
  const { data, error } = useApi<any[]>(`/api/v1/adaptation/sections/${s}`);
  return (
    <>
      <h1>Drama-Driven Discovery</h1>
      <div className="row" style={{ flexWrap: "wrap" }}>
        {SECTIONS.map(([k, label]) => <button key={k} className={k === s ? "primary" : ""} onClick={() => setS(k)}>{label} ({counts?.[k] ?? "…"})</button>)}
      </div>
      <Err e={error} />
      <div className="cards" style={{ display: "grid", gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))", gap: 12, marginTop: 12 }}>
        {data?.map((r) => <div key={r.factory_drama_id} className="panel">
          <div className="row">
            {r.poster_url && <img src={r.poster_url} alt="" style={{ width: 70 }} />}
            {r.novel_cover_url && <img src={r.novel_cover_url} alt="" style={{ width: 55 }} />}
          </div>
          <b>{r.title_en || r.title_ru}</b> <span className="zh">{r.title_zh}</span>
          <div className="muted">{r.title_ru}</div>
          <div>{t("premiere")}: {r.premiere_date || "—"} <Badge v={r.release_status} /></div>
          <div className="zh">{t("original_novel")}: {r.novel_title_zh || "—"} {r.author_zh && `· ${r.author_zh}`}</div>
          <div className="muted">{Object.entries(r.popularity || {}).map(([k, v]: any) => `${k} ${v.value}`).join(" · ") || t("unknown")}</div>
          <div>{t("languages")}: {r.languages.join(", ") || "—"} · <Badge v={r.match_status} /> · {r.search_status}</div>
          <div>{t("priority")}: <b>{r.priority ?? "—"}</b> <span className="muted">{r.priority_queue}</span>
            {r.premiere_plan && <> · <Badge v={r.premiere_plan.status} /></>}</div>
          {r.work_id && <Link href={`/adaptation/works/${r.work_id}`}>{t("open")} →</Link>}
        </div>)}
      </div>
      {data && data.length === 0 && <div className="muted">{t("empty")}</div>}
    </>
  );
}
