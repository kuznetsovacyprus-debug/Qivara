"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { fmtDate, useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

export default function Settings() {
  const { t } = useT();
  const { data: me, reload: rme } = useApi<any>("/api/auth/me");
  const { data: settings, reload: rs } = useApi<any>("/api/settings");
  const { data: sys } = useApi<any>("/api/system/config");
  const isAdmin = me?.user?.role === "admin";
  const { data: users, reload: ru } = useApi<any[]>(isAdmin ? "/api/users" : null, [isAdmin]);
  const { data: keys, reload: rk } = useApi<any[]>(isAdmin ? "/api/api-keys" : null, [isAdmin]);
  const { data: audit } = useApi<any[]>(isAdmin ? "/api/audit?limit=100" : null, [isAdmin]);
  const { data: notes, reload: rn } = useApi<any[]>("/api/notifications?limit=50");
  const { data: preview } = useApi<any>("/api/reports/daily-preview");
  const [u, setU] = useState<any>({ email: "", password: "", role: "viewer" });
  const [k, setK] = useState<any>({ name: "", role: "viewer", scopes: "*" });
  const [newKey, setNewKey] = useState<string | null>(null);
  const [mfa, setMfa] = useState<any>(null);
  const [code, setCode] = useState("");
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  return (
    <>
      <h1>{t("settings")}</h1>
      <Err e={err} />
      <h2>Account / MFA</h2>
      <div className="panel">
        {me?.user && <div>{me.user.email} · {me.user.role} · MFA: {me.user.mfa_enabled ? "enabled" : "disabled"}</div>}
        {me?.require_admin_mfa && !me?.mfa_session && isAdmin && <div className="err">MFA is required for administrators. Enrol below.</div>}
        {!me?.user?.mfa_enabled && <div className="row" style={{ marginTop: 8 }}>
          <button onClick={() => run(async () => setMfa(await api("/api/auth/mfa/setup", { method: "POST" })))}>Set up MFA</button>
          {mfa && <><span className="mono">{mfa.secret}</span><input placeholder="6-digit code" value={code} onChange={(e) => setCode(e.target.value)} />
            <button className="primary" onClick={() => run(async () => { await api("/api/auth/mfa/enable", { body: { code } }); setMfa(null); rme(); })}>Enable</button></>}
        </div>}
        {mfa && <div className="muted mono">{mfa.otpauth_uri}</div>}
      </div>

      <h2>Runtime</h2>
      <div className="panel">
        <pre>{JSON.stringify(sys, null, 2)}</pre>
        {settings && Object.entries(settings).map(([key, val]) => (
          <div className="row" key={key} style={{ marginBottom: 6 }}><span style={{ width: 260 }} className="mono">{key}</span>
            <input defaultValue={val === null ? "" : String(val)} disabled={!isAdmin} onBlur={(e) => run(async () => {
              const raw = e.target.value; let v: any = raw;
              if (raw === "") v = null; else if (raw === "true" || raw === "false") v = raw === "true"; else if (!isNaN(Number(raw))) v = Number(raw);
              if (v !== val) { await api(`/api/settings/${key}`, { method: "PUT", body: { value: v } }); rs(); }
            })} /></div>))}
      </div>

      <h2>{t("notifications")}</h2>
      <div className="panel">
        <div className="row"><button onClick={() => run(async () => { const r = await api("/api/notifications/test", { method: "POST" }); setErr(`telegram configured: ${r.configured}, sent: ${r.sent ?? 0}`); rn(); })} disabled={!isAdmin}>Send test notification</button></div>
        <details><summary>Daily report preview</summary><pre>{preview?.text}</pre></details>
        <table><tbody>{notes?.map((n) => <tr key={n.id}><td>{fmtDate(n.created_at)}</td><td><Badge v={n.severity} /></td><td>{n.category}</td><td>{n.title}</td><td><Badge v={n.status} /></td><td className="err">{n.error}</td></tr>)}</tbody></table>
      </div>

      {isAdmin && <>
        <h2>{t("users")}</h2>
        <table><tbody>{users?.map((x) => <tr key={x.id}><td>{x.email}</td><td>
          <select value={x.role} onChange={(e) => run(async () => { await api(`/api/users/${x.id}`, { method: "PATCH", body: { role: e.target.value } }); ru(); })}>{["admin", "editor", "operator", "viewer"].map((r) => <option key={r}>{r}</option>)}</select></td>
          <td>MFA {x.mfa_enabled ? "on" : "off"}</td><td>{x.is_active ? "active" : "inactive"}</td><td>{fmtDate(x.last_login_at)}</td>
          <td><button onClick={() => run(async () => { await api(`/api/users/${x.id}`, { method: "PATCH", body: { is_active: !x.is_active } }); ru(); })}>{x.is_active ? "deactivate" : "activate"}</button></td></tr>)}</tbody></table>
        <div className="panel row"><input placeholder="email" value={u.email} onChange={(e) => setU({ ...u, email: e.target.value })} /><input type="password" placeholder="password (10+)" value={u.password} onChange={(e) => setU({ ...u, password: e.target.value })} />
          <select value={u.role} onChange={(e) => setU({ ...u, role: e.target.value })}>{["admin", "editor", "operator", "viewer"].map((r) => <option key={r}>{r}</option>)}</select>
          <button className="primary" onClick={() => run(async () => { await api("/api/users", { body: u }); setU({ email: "", password: "", role: "viewer" }); ru(); })}>{t("create")}</button></div>

        <h2>{t("api_keys")}</h2>
        {newKey && <div className="note">New key (shown once): <span className="mono">{newKey}</span></div>}
        <table><tbody>{keys?.map((x) => <tr key={x.id}><td>{x.name}</td><td className="mono">{x.prefix}…</td><td>{x.role}</td><td>{x.scopes.join(",")}</td><td>{fmtDate(x.last_used_at)}</td>
          <td>{x.revoked_at ? <Badge v="revoked" /> : <button className="danger" onClick={() => run(async () => { await api(`/api/api-keys/${x.id}/revoke`, { method: "POST" }); rk(); })}>revoke</button>}</td></tr>)}</tbody></table>
        <div className="panel row"><input placeholder="name" value={k.name} onChange={(e) => setK({ ...k, name: e.target.value })} />
          <select value={k.role} onChange={(e) => setK({ ...k, role: e.target.value })}>{["admin", "editor", "operator", "viewer"].map((r) => <option key={r}>{r}</option>)}</select>
          <input placeholder="scopes (comma)" value={k.scopes} onChange={(e) => setK({ ...k, scopes: e.target.value })} />
          <button className="primary" onClick={() => run(async () => { const r = await api("/api/api-keys", { body: { ...k, scopes: k.scopes.split(",").map((s: string) => s.trim()).filter(Boolean) } }); setNewKey(r.key); rk(); })}>{t("create")}</button></div>

        <h2>{t("audit")}</h2>
        <table><tbody>{audit?.map((a) => <tr key={a.id}><td>{fmtDate(a.created_at)}</td><td>{a.actor}</td><td>{a.action}</td><td className="mono">{a.target_type} {a.target_id}</td><td className="mono">{JSON.stringify(a.details).slice(0, 200)}</td></tr>)}</tbody></table>
      </>}
    </>
  );
}
