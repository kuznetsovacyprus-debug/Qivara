"use client";
import Link from "next/link";
import { Badge, Err } from "@/components/Shell";
import { useApi, fmtDate } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Dashboard() {
  const { t } = useT();
  const { data: d, error, reload } = useApi<any>("/api/dashboard");
  const { data: cfg } = useApi<any>("/api/system/config");
  const stat = (k: string, v: any) => <div className="stat"><div className="v">{v ?? 0}</div><div className="k">{k}</div></div>;
  return (
    <>
      <div className="row" style={{ justifyContent: "space-between" }}><h1>{t("dashboard")}</h1><button onClick={reload}>{t("refresh")}</button></div>
      <Err e={error} />
      {cfg && !cfg.ai_live_calls_enabled && <div className="note">{t("live_off")}</div>}
      {cfg && !cfg.telegram_configured && <div className="note">Telegram: QF_TELEGRAM_BOT_TOKEN / QF_TELEGRAM_CHAT_ID not set — alerts are stored but not delivered.</div>}
      {d && (
        <>
          <div className="grid">
            {stat("Novels", Object.values(d.novels || {}).reduce((a: number, b: any) => a + b, 0))}
            {stat("Chapters fetched", d.chapters?.fetched)}
            {stat("Chapters incomplete/missing", (d.chapters?.incomplete || 0) + (d.chapters?.missing || 0) + (d.chapters?.error || 0))}
            {stat("Job backlog", d.last_24h.backlog)}
            {stat("Dead-letter jobs", d.last_24h.dead_letter)}
            {stat("Open parser reports", d.open_parser_reports)}
            {stat("Critical alerts 24h", d.last_24h.critical_alerts)}
            {stat("AI spend 24h", d.last_24h.ai_cost.map((c: any) => `${c.amount.toFixed(2)} ${c.currency}`).join(", ") || "0")}
          </div>
          <h2>{t("jobs")}</h2>
          <div className="row">{Object.entries(d.jobs_by_status).map(([k, v]) => <span key={k}><Badge v={k} /> {String(v)}</span>)}</div>
          <h2>{t("sources")}</h2>
          <div className="row">{Object.entries(d.sources).map(([k, v]) => <span key={k}><Badge v={k} /> {String(v)}</span>)}</div>
          <h2>{t("budgets")}</h2>
          <table><thead><tr><th>Scope</th><th>Period</th><th>Spent / limit</th><th>%</th></tr></thead><tbody>
            {d.budgets.map((b: any) => <tr key={b.id}><td>{b.scope} {b.scope_value}</td><td>{b.period}</td><td>{b.spent.toFixed(4)} / {b.limit} {b.currency}</td><td>{b.pct?.toFixed(1)}</td></tr>)}
            {!d.budgets.length && <tr><td colSpan={4} className="muted">No budgets configured. <Link href="/costs">Set limits</Link></td></tr>}
          </tbody></table>
          <h2>Recent failures</h2>
          <table><tbody>{d.recent_failures.map((j: any) => <tr key={j.id}><td><Link href={`/jobs/${j.id}`}>{j.job_type}</Link></td><td><Badge v={j.status} /></td><td className="err">{j.error}</td><td>{fmtDate(j.at)}</td></tr>)}
            {!d.recent_failures.length && <tr><td className="muted">None</td></tr>}</tbody></table>
        </>
      )}
    </>
  );
}
