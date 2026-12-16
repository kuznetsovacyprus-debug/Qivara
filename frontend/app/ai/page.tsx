"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

function ProviderModels({ providers, onDone }: { providers: any[]; onDone: () => void }) {
  const { t } = useT();
  const [pid, setPid] = useState<string>("");
  const [match, setMatch] = useState("");
  const [list, setList] = useState<any>(null);
  const [sel, setSel] = useState<string[]>([]);
  const [rep, setRep] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const id = pid || providers.find((p) => p.name === "Atlas Cloud")?.id || "";
  const run = async (fn: () => Promise<void>) => { setErr(null); setBusy(true); try { await fn(); } catch (e) { setErr((e as Error).message); } finally { setBusy(false); } };
  const load = () => run(async () => { setRep(null); setSel([]); setList(await api(`/api/ai/providers/${id}/remote-models${match ? `?match=${encodeURIComponent(match)}` : ""}`)); });
  return (
    <div className="panel">
      <h3>{t("prov_models_from")}</h3>
      <div className="muted">{t("prov_import_note")}</div>
      <div className="row">
        <select value={id} onChange={(e) => setPid(e.target.value)}>{providers.filter((p) => !p.is_mock).map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
        <input placeholder={t("prov_filter")} value={match} onChange={(e) => setMatch(e.target.value)} />
        <button onClick={load} disabled={busy || !id}>{t("prov_load")}</button>
        <button className="primary" disabled={busy || !sel.length} onClick={() => run(async () => { setRep(await api(`/api/ai/providers/${id}/import-models`, { body: { external_model_ids: sel } })); onDone(); load(); })}>{t("prov_import")} ({sel.length})</button>
      </div>
      <Err e={err} />
      {rep && <pre>{JSON.stringify(rep, null, 1)}</pre>}
      {list && <><div className="muted">{list.connection_status} · {list.remote_model_count} · {list.price_source}</div>
        <table><thead><tr><th></th><th>model id</th><th>in / cached / out USD per 1M</th><th>context / max out</th><th>family / type</th><th>registry</th></tr></thead>
          <tbody>{list.models.map((m: any) => <tr key={m.external_model_id}>
            <td><input type="checkbox" disabled={m.in_registry} checked={sel.includes(m.external_model_id)} onChange={(e) => setSel(e.target.checked ? [...sel, m.external_model_id] : sel.filter((x) => x !== m.external_model_id))} /></td>
            <td className="mono">{m.external_model_id}<div className="muted">{m.display_name}</div></td>
            <td>{m.priced ? `${m.input_price_per_million} / ${m.cached_input_price ?? "—"} / ${m.output_price_per_million}` : <Badge v="no price" />}</td>
            <td>{m.context_window ?? "—"} / {m.max_output_tokens ?? "—"}</td>
            <td>{m.family ?? "—"} {m.model_type === "machine_translation" && <Badge v="MT" />}</td>
            <td>{m.in_registry ? <Badge v={m.enabled ? "enabled" : "disabled"} /> : "—"}</td></tr>)}</tbody></table></>}
    </div>
  );
}

function Families({ onDone }: { onDone: () => void }) {
  const { t } = useT();
  const { data: fams, reload } = useApi<any[]>("/api/ai/families");
  const [f, setF] = useState<any>({ key: "", title: "", vendor: "", patterns: "", mt_patterns: "" });
  const [err, setErr] = useState<string | null>(null);
  const [rep, setRep] = useState<any>(null);
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const list = (s: string) => s.split(",").map((x) => x.trim()).filter(Boolean);
  return (
    <div className="panel">
      <h3>{t("fam_title")}</h3>
      <div className="muted">{t("fam_note")}</div>
      <Err e={err} />
      <table><thead><tr><th>key</th><th>title / vendor</th><th>patterns</th><th>MT patterns</th><th>models</th><th>direct API</th><th></th></tr></thead>
        <tbody>{fams?.map((x) => <tr key={x.id}><td className="mono">{x.key}</td><td>{x.title}<div className="muted">{x.vendor}</div></td>
          <td className="mono">{x.patterns.join(", ")}</td><td className="mono">{x.mt_patterns.join(", ") || "—"}</td><td>{x.model_count}</td>
          <td className="mono">{x.direct_api?.base_url || "—"}</td>
          <td><button onClick={() => run(async () => { await api(`/api/ai/families/${x.id}`, { method: "PATCH", body: { enabled: !x.enabled } }); reload(); })}>{x.enabled ? "on" : "off"}</button></td></tr>)}</tbody></table>
      <div className="form-grid">
        {["key", "title", "vendor", "patterns", "mt_patterns"].map((k) => <div key={k}><label>{k}{k.includes("patterns") ? " (comma-separated)" : ""}</label><input value={f[k]} onChange={(e) => setF({ ...f, [k]: e.target.value })} /></div>)}
        <div><button className="primary" disabled={!f.key || !f.title} onClick={() => run(async () => { await api("/api/ai/families", { body: { ...f, patterns: list(f.patterns), mt_patterns: list(f.mt_patterns) } }); setF({ key: "", title: "", vendor: "", patterns: "", mt_patterns: "" }); reload(); })}>{t("create")}</button></div>
        <div><button onClick={() => run(async () => { setRep(await api("/api/ai/families/reclassify", { body: {} })); onDone(); reload(); })}>{t("fam_reclassify")}</button></div>
      </div>
      {rep && <pre>{JSON.stringify(rep, null, 1)}</pre>}
    </div>
  );
}

export default function AI() {
  const { t } = useT();
  const { data: meta } = useApi<any>("/api/ai/meta");
  const { data: providers, reload: rp } = useApi<any[]>("/api/ai/providers");
  const { data: models, reload: rm } = useApi<any[]>("/api/ai/models");
  const { data: routes, reload: rr } = useApi<any[]>("/api/ai/routes");
  const { data: cfg } = useApi<any>("/api/system/config");
  const [p, setP] = useState<any>({ name: "", kind: "openai_compatible", base_url: "", api_key_env: "", api_key: "" });
  const [m, setM] = useState<any>({ provider_id: "", model_name: "", currency: "USD", input_price_per_mtok: 0, output_price_per_mtok: 0, context_window: 128000, max_output_tokens: 8192, default_params: "{}" });
  const [r, setR] = useState<any>({ task_type: "translation_en", primary_model_id: "", fallback_model_ids: [], prompt_version: "v1", params: "{}", reasoning: "default" });
  const [test, setTest] = useState<any>(null);
  const [err, setErr] = useState<string | null>(null);
  const run = async (fn: () => Promise<void>) => { setErr(null); try { await fn(); } catch (e) { setErr((e as Error).message); } };
  const mname = (id: string) => models?.find((x) => x.id === id)?.model_name ?? id;
  return (
    <>
      <h1>{t("ai")}</h1>
      {cfg && !cfg.ai_live_calls_enabled && <div className="note">{t("live_off")}</div>}
      <Err e={err} />
      <h2>{t("providers")}</h2>
      <table><thead><tr><th>Name</th><th>Kind</th><th>Base URL</th><th>Key</th><th>{t("prov_status")}</th><th>Enabled</th></tr></thead>
        <tbody>{providers?.map((x) => <tr key={x.id}><td>{x.name}{x.is_mock && <div className="muted">{t("mock_note")}</div>}</td><td>{x.kind}</td><td className="mono">{x.base_url}</td>
          <td>{x.api_key_stored ? "stored (encrypted)" : x.api_key_env ? `env ${x.api_key_env}` : "—"} {x.api_key_available ? <Badge v="ok" /> : !x.is_mock && <Badge v="missing" />}<div className="muted">auth {x.auth_type}</div></td>
          <td>{!x.is_mock && <><Badge v={x.connection_status} /> {x.remote_model_count != null && <span className="muted">{x.remote_model_count} models</span>}
            {x.connection_error && <div className="muted">{x.connection_error}</div>}
            <div className="muted">{x.last_connection_check ? new Date(x.last_connection_check).toLocaleString() : ""}</div>
            <button onClick={() => run(async () => { await api(`/api/ai/providers/${x.id}/check`, { body: {} }); rp(); })}>{t("prov_check")}</button></>}</td>
          <td><button onClick={() => run(async () => { await api(`/api/ai/providers/${x.id}`, { method: "PATCH", body: { enabled: !x.enabled } }); rp(); })}>{x.enabled ? "on" : "off"}</button></td></tr>)}</tbody></table>
      <div className="panel form-grid">
        <div><label>name</label><input value={p.name} onChange={(e) => setP({ ...p, name: e.target.value })} /></div>
        <div><label>kind</label><select value={p.kind} onChange={(e) => setP({ ...p, kind: e.target.value })}>{meta?.provider_kinds.map((k: string) => <option key={k}>{k}</option>)}</select></div>
        <div><label>base_url</label><input value={p.base_url} onChange={(e) => setP({ ...p, base_url: e.target.value })} /></div>
        <div><label>auth_type</label><select value={p.auth_type ?? "bearer"} onChange={(e) => setP({ ...p, auth_type: e.target.value })}>{(meta?.auth_types ?? ["bearer"]).map((k: string) => <option key={k}>{k}</option>)}</select></div>
        <div><label>api_key_env (env var name)</label><input value={p.api_key_env} onChange={(e) => setP({ ...p, api_key_env: e.target.value })} /></div>
        <div><label>api_key (write-only, encrypted)</label><input type="password" value={p.api_key} onChange={(e) => setP({ ...p, api_key: e.target.value })} /></div>
        <div><button className="primary" disabled={!p.name} onClick={() => run(async () => { await api("/api/ai/providers", { body: { ...p, base_url: p.base_url || null, api_key_env: p.api_key_env || null, api_key: p.api_key || null } }); setP({ ...p, name: "", api_key: "" }); rp(); })}>{t("create")}</button></div>
      </div>

      {providers && <ProviderModels providers={providers} onDone={rm} />}
      <Families onDone={rm} />

      <h2>{t("models")}</h2>
      <table><thead><tr><th>Model</th><th>{t("model_type")}</th><th>Provider</th><th>Price in / out per 1M tok</th><th>Context / max out</th><th>Params</th><th>Enabled</th></tr></thead>
        <tbody>{models?.map((x) => <tr key={x.id}><td className="mono">{x.model_name}<div className="muted">{x.model_family ?? ""}</div></td><td>{x.model_type === "machine_translation" ? <><Badge v="MT" /><div className="muted">{x.prompt_template_set}</div></> : x.model_type}</td><td>{providers?.find((y) => y.id === x.provider_id)?.name}</td>
          <td>{x.input_price_per_mtok} / {x.output_price_per_mtok} {x.currency}</td><td>{x.context_window} / {x.max_output_tokens}</td><td className="mono">{JSON.stringify(x.default_params)}</td>
          <td><button onClick={() => run(async () => { await api(`/api/ai/models/${x.id}`, { method: "PATCH", body: { enabled: !x.enabled } }); rm(); })}>{x.enabled ? "on" : "off"}</button>{x.availability_note && <div className="muted" style={{ maxWidth: 240 }}>{x.availability_note}</div>}</td></tr>)}</tbody></table>
      <div className="panel form-grid">
        <div><label>provider</label><select value={m.provider_id} onChange={(e) => setM({ ...m, provider_id: e.target.value })}><option value="">—</option>{providers?.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></div>
        {["model_name", "currency", "input_price_per_mtok", "output_price_per_mtok", "context_window", "max_output_tokens"].map((k) => <div key={k}><label>{k}</label><input value={m[k]} onChange={(e) => setM({ ...m, [k]: e.target.value })} /></div>)}
        <div><label>{t("model_type")}</label><select value={m.model_type ?? ""} onChange={(e) => setM({ ...m, model_type: e.target.value || undefined })}><option value="">auto</option>{(meta?.model_types ?? []).map((k: string) => <option key={k}>{k}</option>)}</select></div>
        <div><label>default_params (JSON)</label><input value={m.default_params} onChange={(e) => setM({ ...m, default_params: e.target.value })} /></div>
        <div><button className="primary" disabled={!m.provider_id || !m.model_name} onClick={() => run(async () => { await api("/api/ai/models", { body: { ...m, default_params: JSON.parse(m.default_params || "{}"), input_price_per_mtok: Number(m.input_price_per_mtok), output_price_per_mtok: Number(m.output_price_per_mtok), context_window: Number(m.context_window), max_output_tokens: Number(m.max_output_tokens) } }); rm(); })}>{t("create")}</button></div>
      </div>

      <h2>{t("routes")}</h2>
      <table><thead><tr><th>Task</th><th>Primary</th><th>Fallbacks</th><th>Prompt version</th><th>Reasoning</th><th></th><th>{t("test")}</th></tr></thead>
        <tbody>{routes?.map((x) => <tr key={x.id}><td>{x.task_type}</td><td className="mono">{mname(x.primary_model_id)}</td><td className="mono">{x.fallback_model_ids.map(mname).join(" → ")}</td><td>{x.prompt_version}</td><td>{x.reasoning}</td>
          <td><button onClick={() => setR({ task_type: x.task_type, primary_model_id: x.primary_model_id, fallback_model_ids: x.fallback_model_ids, prompt_version: x.prompt_version, params: JSON.stringify(x.params || {}), reasoning: x.reasoning || "default" })}>edit</button></td>
          <td><button onClick={() => run(async () => setTest(await api("/api/ai/test", { body: { task_type: x.task_type } })))}>{t("test")}</button></td></tr>)}</tbody></table>
      {test && <pre>{JSON.stringify(test, null, 2)}</pre>}
      <div className="panel form-grid">
        <div><label>task_type</label><select value={r.task_type} onChange={(e) => setR({ ...r, task_type: e.target.value })}>{meta?.task_types.map((k: string) => <option key={k}>{k}</option>)}</select></div>
        <div><label>primary model</label><select value={r.primary_model_id} onChange={(e) => setR({ ...r, primary_model_id: e.target.value })}><option value="">—</option>{models?.filter((x) => x.model_type !== "machine_translation").map((x) => <option key={x.id} value={x.id}>{x.model_name}</option>)}</select></div>
        <div><label>fallbacks (ctrl-click)</label><select multiple value={r.fallback_model_ids} onChange={(e) => setR({ ...r, fallback_model_ids: Array.from(e.target.selectedOptions).map((o) => o.value) })}>{models?.filter((x) => x.model_type !== "machine_translation").map((x) => <option key={x.id} value={x.id}>{x.model_name}</option>)}</select></div>
        <div><label>prompt_version</label><input value={r.prompt_version} onChange={(e) => setR({ ...r, prompt_version: e.target.value })} /></div>
        <div><label>reasoning (off = no thinking where the model supports a switch)</label><select value={r.reasoning} onChange={(e) => setR({ ...r, reasoning: e.target.value })}>{["default", "off", "on"].map((k) => <option key={k}>{k}</option>)}</select></div>
        <div><label>params (JSON)</label><input value={r.params} onChange={(e) => setR({ ...r, params: e.target.value })} /></div>
        <div><button className="primary" disabled={!r.primary_model_id} onClick={() => run(async () => { await api("/api/ai/routes", { method: "PUT", body: { ...r, params: JSON.parse(r.params || "{}") } }); rr(); })}>{t("save")}</button></div>
      </div>
    </>
  );
}
