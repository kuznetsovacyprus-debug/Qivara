"use client";
import { useState } from "react";
import { Badge, Err } from "@/components/Shell";
import { api } from "@/lib/api";
import { useApi } from "@/lib/hooks";
import { useT } from "@/lib/i18n";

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
      <table><thead><tr><th>Name</th><th>Kind</th><th>Base URL</th><th>Key</th><th>Enabled</th></tr></thead>
        <tbody>{providers?.map((x) => <tr key={x.id}><td>{x.name}{x.is_mock && <div className="muted">{t("mock_note")}</div>}</td><td>{x.kind}</td><td className="mono">{x.base_url}</td>
          <td>{x.api_key_stored ? "stored (encrypted)" : x.api_key_env ? `env ${x.api_key_env}` : "—"} {x.api_key_available ? <Badge v="ok" /> : !x.is_mock && <Badge v="missing" />}</td>
          <td><button onClick={() => run(async () => { await api(`/api/ai/providers/${x.id}`, { method: "PATCH", body: { enabled: !x.enabled } }); rp(); })}>{x.enabled ? "on" : "off"}</button></td></tr>)}</tbody></table>
      <div className="panel form-grid">
        <div><label>name</label><input value={p.name} onChange={(e) => setP({ ...p, name: e.target.value })} /></div>
        <div><label>kind</label><select value={p.kind} onChange={(e) => setP({ ...p, kind: e.target.value })}>{meta?.provider_kinds.map((k: string) => <option key={k}>{k}</option>)}</select></div>
        <div><label>base_url</label><input value={p.base_url} onChange={(e) => setP({ ...p, base_url: e.target.value })} /></div>
        <div><label>api_key_env (env var name)</label><input value={p.api_key_env} onChange={(e) => setP({ ...p, api_key_env: e.target.value })} /></div>
        <div><label>api_key (write-only, encrypted)</label><input type="password" value={p.api_key} onChange={(e) => setP({ ...p, api_key: e.target.value })} /></div>
        <div><button className="primary" disabled={!p.name} onClick={() => run(async () => { await api("/api/ai/providers", { body: { ...p, base_url: p.base_url || null, api_key_env: p.api_key_env || null, api_key: p.api_key || null } }); setP({ ...p, name: "", api_key: "" }); rp(); })}>{t("create")}</button></div>
      </div>

      <h2>{t("models")}</h2>
      <table><thead><tr><th>Model</th><th>Provider</th><th>Price in / out per 1M tok</th><th>Context / max out</th><th>Params</th></tr></thead>
        <tbody>{models?.map((x) => <tr key={x.id}><td className="mono">{x.model_name}</td><td>{providers?.find((y) => y.id === x.provider_id)?.name}</td>
          <td>{x.input_price_per_mtok} / {x.output_price_per_mtok} {x.currency}</td><td>{x.context_window} / {x.max_output_tokens}</td><td className="mono">{JSON.stringify(x.default_params)}</td></tr>)}</tbody></table>
      <div className="panel form-grid">
        <div><label>provider</label><select value={m.provider_id} onChange={(e) => setM({ ...m, provider_id: e.target.value })}><option value="">—</option>{providers?.map((x) => <option key={x.id} value={x.id}>{x.name}</option>)}</select></div>
        {["model_name", "currency", "input_price_per_mtok", "output_price_per_mtok", "context_window", "max_output_tokens"].map((k) => <div key={k}><label>{k}</label><input value={m[k]} onChange={(e) => setM({ ...m, [k]: e.target.value })} /></div>)}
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
        <div><label>primary model</label><select value={r.primary_model_id} onChange={(e) => setR({ ...r, primary_model_id: e.target.value })}><option value="">—</option>{models?.map((x) => <option key={x.id} value={x.id}>{x.model_name}</option>)}</select></div>
        <div><label>fallbacks (ctrl-click)</label><select multiple value={r.fallback_model_ids} onChange={(e) => setR({ ...r, fallback_model_ids: Array.from(e.target.selectedOptions).map((o) => o.value) })}>{models?.map((x) => <option key={x.id} value={x.id}>{x.model_name}</option>)}</select></div>
        <div><label>prompt_version</label><input value={r.prompt_version} onChange={(e) => setR({ ...r, prompt_version: e.target.value })} /></div>
        <div><label>reasoning (off = no thinking where the model supports a switch)</label><select value={r.reasoning} onChange={(e) => setR({ ...r, reasoning: e.target.value })}>{["default", "off", "on"].map((k) => <option key={k}>{k}</option>)}</select></div>
        <div><label>params (JSON)</label><input value={r.params} onChange={(e) => setR({ ...r, params: e.target.value })} /></div>
        <div><button className="primary" disabled={!r.primary_model_id} onClick={() => run(async () => { await api("/api/ai/routes", { method: "PUT", body: { ...r, params: JSON.parse(r.params || "{}") } }); rr(); })}>{t("save")}</button></div>
      </div>
    </>
  );
}
