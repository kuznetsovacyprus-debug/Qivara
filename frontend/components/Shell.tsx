"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { useT } from "@/lib/i18n";

const NAV = [
  ["/", "dashboard"], ["/novels", "novels"], ["/sources", "sources"], ["/imports", "imports"], ["/discovery", "discovery"], ["/dramas", "dramas"], ["/qdrama", "qd_catalog"], ["/qdrama/providers", "qd_providers"], ["/qdrama/tester", "qd_tester"], ["/adaptation", "adaptation"], ["/adaptations", "adaptations"], ["/adaptations/discovery", "drama_discovery"], ["/illustration", "illustration"], ["/edition", "edition"], ["/reports", "reports"], ["/jobs", "jobs"],
  ["/ai", "ai"], ["/ai/lab", "ai_lab"], ["/ai/benchmarks", "benchmark_lab"], ["/costs", "costs"], ["/settings", "settings"],
];

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname();
  const router = useRouter();
  const { t, lang, setLang } = useT();
  const [me, setMe] = useState<any>(null);
  useEffect(() => { if (path !== "/login") api("/api/auth/me").then(setMe).catch(() => {}); }, [path]);
  if (path === "/login") return <>{children}</>;
  return (
    <div className="shell">
      <nav className="side">
        <div className="brand">Qivara Factory</div>
        {NAV.map(([href, key]) => (
          <Link key={href} href={href} className={(["/", "/qdrama", "/adaptation", "/adaptations"].includes(href) ? path === href : path.startsWith(href)) ? "active" : ""}>{t(key)}</Link>
        ))}
        <div style={{ marginTop: 24, padding: "0 10px", fontSize: 12, color: "#94a3b8" }}>
          <div>{me?.user?.email} ({me?.user?.role})</div>
          <div className="row" style={{ marginTop: 8 }}>
            <button onClick={() => setLang(lang === "ru" ? "en" : "ru")}>{lang === "ru" ? "EN" : "RU"}</button>
            <button onClick={async () => { await api("/api/auth/logout", { method: "POST" }).catch(() => {}); router.push("/login"); }}>{t("logout")}</button>
          </div>
        </div>
      </nav>
      <main className="main">{children}</main>
    </div>
  );
}

export function Badge({ v }: { v?: string | null }) {
  return <span className={`badge b-${v}`}>{v ?? "—"}</span>;
}

export function Err({ e }: { e?: string | null }) {
  return e ? <div className="err">{e}</div> : null;
}
