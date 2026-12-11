"use client";
import Link from "next/link";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Reports() {
  const { t } = useT();
  const [resolved, setResolved] = useState(false);
  const { data, error, reload } = useApi<any[]>(`/api/sources/-/reports?resolved=${resolved}`, [resolved]);
  return (
    <>
      <h1>{t("reports")}</h1>
      <div className="row panel"><label><input type="checkbox" checked={resolved} onChange={(e) => setResolved(e.target.checked)} /> show resolved</label><button onClick={reload}>{t("refresh")}</button></div>
      <Err e={error} />
      <table><thead><tr><th>{t("created")}</th><th>Severity</th><th>Kind</th><th>Message</th><th></th></tr></thead>
        <tbody>{data?.map((r) => <tr key={r.id}><td>{fmtDate(r.created_at)}</td><td><Badge v={r.severity} /></td><td>{r.kind}</td>
          <td>{r.message}{r.novel_id && <> · <Link href={`/novels/${r.novel_id}`}>novel</Link></>}{r.source_id && <> · <Link href={`/sources/${r.source_id}`}>source</Link></>}
            {r.url && <div className="mono muted">{r.url}</div>}</td>
          <td>{!r.resolved && <button onClick={async () => { await api(`/api/sources/-/reports/${r.id}/resolve`, { method: "POST" }); reload(); }}>{t("resolve")}</button>}</td></tr>)}</tbody></table>
    </>
  );
}
