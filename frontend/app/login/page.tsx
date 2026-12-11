"use client";
import { useRouter } from "next/navigation";
import { useState } from "react";
import { api, ApiError } from "@/lib/api";
import { useT } from "@/lib/i18n";

export default function Login() {
  const { t } = useT();
  const router = useRouter();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [totp, setTotp] = useState("");
  const [needMfa, setNeedMfa] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setErr(null);
    try {
      const r = await api("/api/auth/login", { body: { email, password, totp: totp || undefined } });
      router.push(r.mfa_enrolment_required ? "/settings" : "/");
    } catch (ex) {
      const d = (ex as ApiError).detail as any;
      if (d?.code === "mfa_required") setNeedMfa(true);
      else setErr((ex as Error).message);
    }
  }
  return (
    <div className="login panel">
      <h1>Qivara Factory</h1>
      <form onSubmit={submit}>
        <label>{t("email")}</label><input style={{ width: "100%" }} value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" />
        <label style={{ marginTop: 8 }}>{t("password")}</label><input style={{ width: "100%" }} type="password" value={password} onChange={(e) => setPassword(e.target.value)} autoComplete="current-password" />
        {needMfa && (<><label style={{ marginTop: 8 }}>{t("totp")}</label><input style={{ width: "100%" }} value={totp} onChange={(e) => setTotp(e.target.value)} inputMode="numeric" autoFocus /></>)}
        <div style={{ marginTop: 12 }}><button className="primary" type="submit">{t("submit")}</button></div>
        {err && <div className="err" style={{ marginTop: 8 }}>{err}</div>}
      </form>
    </div>
  );
}
