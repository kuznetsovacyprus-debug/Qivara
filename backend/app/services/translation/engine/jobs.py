"""Translation jobs: reproducible configuration, chunk checkpoints, retry / split / fallback, assembly.

create_job freezes everything a result depends on (source segments and their hash, target language, domain
profile version, models with provider and endpoint, adapter and template set, mode policy, parameters sent and
dropped, chunk budget, terminology and context snapshots) and plans the chunks. run_job translates pending chunks
in order and commits after each one, so a stop (pause, kill switch, budget, worker restart) resumes at the first
unfinished chunk and never pays twice for a finished one.

Every request goes through the AI Router (complete_with_model): budgets, ledger, price snapshot, retries of safe
errors, circuits, pause and kill switch are the router's, not duplicated here. The runner adds what is specific to
translation:
- context overflow or an answer cut by the output limit: the chunk is split in two (down to single segments, then
  sentences) and retried;
- MT answer whose paragraphs do not match the segments: retried segment by segment;
- segments failing the checks: retried alone once, then the next model of the job (fallback);
- segments still failing stay in the output with their findings (status review_required): nothing is dropped.

Safety (final stage 2 check, 2026-12-16):
- single runner: a worker claims the job with a lease; a second delivery or a second worker finds it claimed and
  does nothing; the checkpoint is written only while the lease is still ours, and a chunk already done is skipped;
- call journal (translation_calls): every provider answer is stored in its own transaction right after it arrives,
  so a worker dying before the checkpoint replays it on resume instead of paying again. This does not make billing
  exactly-once: if the worker dies inside the provider call itself, the router leaves the ledger row reserved or
  unknown and the duplicate guard refuses to resend it until a person settles it; providers without idempotency
  keys can still bill an interrupted request;
- bounded work: split depth and calls per chunk are limited; past the limit segments go to review;
- unverified context window / output limit: conservative values are used (SAFE_CONTEXT / SAFE_OUTPUT);
- every request, including retries, splits and fallbacks, is reserved against the budgets by the router first, and
  an optional job cost cap (limits.max_cost) is checked before each call;
- the Character Identity Lock is checked again on whole segments after assembly (a split may cut a name apart).

Paid jobs (audit A2/A3, 2026-12-16): a job whose models are not mock runs only with an explicit approval by an admin
that names the exact configuration hash and a maximum budget (max_cost alone is not enough), with live calls on,
budgets in force and no kill switch. Before every request the model, provider, endpoint, mock/live status and prices
are compared with the frozen configuration: any change holds the job until it is approved again (a job created on a
mock model never becomes paid by itself). The approved maximum is reserved atomically by the router as the cost scope
"translation_job:<id>", on the upper bound of each request.
"""
import hashlib
import json
import time
import uuid
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.errors import AIHeld, BudgetExceeded, ProviderError, ValidationFailed
from app.models import AIModel, AIProvider
from app.models.base import utcnow
from app.models.translation_engine import TranslationCall, TranslationChunk, TranslationJob
from app.services.ai import families
from app.services.ai.base import AIResponse
from app.services.ai.pricing import estimate_tokens
from app.services.translation.engine import capabilities, domain, quality
from app.services.translation.engine.adapters import ADAPTER_VERSION, ADAPTERS
from app.services.translation.engine.segments import (
    Budget,
    Segment,
    assemble,
    from_blocks,
    plan_chunks,
    split_long,
)

MAX_SPLIT_DEPTH = 4
CALLS_PER_SEGMENT, CALLS_BASE = 4, 8  # per chunk: base + per segment, every request counted (failed ones too)
SAFE_CONTEXT, SAFE_OUTPUT = 4096, 1024  # used when the context window / output limit of an endpoint is unverified
LEASE_SECONDS = 900
NAME_CODES = ("name_mismatch",)
TRUNCATED = ("length", "max_tokens", "max_output_tokens")


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def model_entry(db: Session, m: AIModel, profile: domain.DomainProfile, target_lang: str) -> dict:
    p = db.get(AIProvider, m.provider_id)
    caps = capabilities.resolve(db, m)
    mt = families.is_mt(m)
    spec = families.match_spec(m.model_name, m.display_name) if mt else None
    ctx = capabilities.value(caps, "context_window", m.context_window)
    mo = capabilities.value(caps, "max_output_tokens", m.max_output_tokens)
    basis = {}
    for key, v in (("context_window", ctx), ("max_output_tokens", mo)):
        if caps[key]["status"] == "unverified" or not v:
            basis[key] = "conservative"  # never trust an unchecked limit: a smaller one only costs more requests
        else:
            basis[key] = caps[key]["status"]
    ctx = int(ctx) if basis["context_window"] != "conservative" else min(int(ctx or SAFE_CONTEXT), SAFE_CONTEXT)
    mo = int(mo) if basis["max_output_tokens"] != "conservative" else min(int(mo or SAFE_OUTPUT), SAFE_OUTPUT)
    if mt and not m.prompt_template_set:
        raise ValidationFailed(f"{m.model_name}: MACHINE_TRANSLATION model without a prompt template set")
    return {"model_id": str(m.id), "model_name": m.model_name, "provider": p.name, "endpoint": p.base_url,
            "provider_kind": p.kind, "model_type": m.model_type, "adapter": "machine_translation" if mt else "general_llm",
            "template_set": m.prompt_template_set if mt else None, "spec_key": m.spec_key,
            "context_window": ctx, "max_output_tokens": mo, "limits_basis": basis,
            "capability_status": {k: caps[k]["status"] for k in ("context_window", "max_output_tokens", "sampling_params")},
            "sampling_params": capabilities.value(caps, "sampling_params"),
            "recommended_params": (spec or {}).get("recommended_params") or {},
            "system_prompt": bool(capabilities.value(caps, "system_prompt", not mt)),
            "price_in": float(m.input_price_per_mtok or 0), "price_out": float(m.output_price_per_mtok or 0),
            "is_mock": bool(p.is_mock or p.kind == "mock")}


# ---------------------------------------------------------------- paid jobs: approval and runtime checks (A2, A3)

def is_paid(job: TranslationJob) -> bool:
    return any(not e.get("is_mock", False) for e in (job.config or {}).get("models", []))


def approval_valid(job: TranslationJob) -> bool:
    a = job.approval or {}
    return bool(a) and not a.get("revoked_at") and a.get("config_sha256") == job.config_sha256 \
        and a.get("max_budget") is not None and float(a["max_budget"]) > 0


def approve_job(db: Session, job: TranslationJob, by: str, max_budget: float | None, confirm_config_sha256: str | None,
                via: str | None = None) -> dict:
    """Explicit approval of a (paid) job: the approver confirms the exact frozen configuration and a maximum budget."""
    if job.status in ("completed", "cancelled"):
        raise ValidationFailed(f"job is {job.status}")
    if confirm_config_sha256 != job.config_sha256:
        raise ValidationFailed("confirm the job's configuration hash (config_sha256) to approve it")
    if max_budget is None or float(max_budget) <= 0:
        raise ValidationFailed("a maximum budget (USD) is required to approve a paid job")
    job.approval = {"by": by, "at": utcnow().isoformat(), "max_budget": float(max_budget),
                    "config_sha256": job.config_sha256, "via": via, "revoked_at": None}
    return job.approval


def revoke_job_approval(job: TranslationJob, by: str) -> None:
    if job.approval:
        job.approval = {**job.approval, "revoked_at": utcnow().isoformat(), "revoked_by": by}


def check_entry(job_id, entry: dict) -> dict:
    """Before every request: the model must still be what was frozen and approved. Returns the live state.
    Raises AIHeld (no request sent) on any change or a missing approval."""
    with session_scope() as db:
        job = db.get(TranslationJob, job_id)
        m = db.get(AIModel, entry["model_id"])
        p = db.get(AIProvider, m.provider_id) if m else None
        if m is None or p is None:
            raise AIHeld(f"{entry['model_name']}: model no longer exists", code="config_changed")
        live = {"provider": p.name, "endpoint": p.base_url, "model_name": m.model_name,
                "is_mock": bool(p.is_mock or p.kind == "mock"), "price_in": float(m.input_price_per_mtok or 0),
                "price_out": float(m.output_price_per_mtok or 0)}
        changed = [k for k, v in live.items() if k in entry and entry[k] != v]
        if entry.get("is_mock") is True and not live["is_mock"]:
            changed.append("mock->live")
        if changed:
            raise AIHeld(f"{entry['model_name']}: configuration changed since approval ({', '.join(sorted(set(changed)))}); "
                         "approve the job again", code="config_changed")
        if not live["is_mock"] and not approval_valid(job):
            raise AIHeld("paid job without a valid approval (configuration hash and maximum budget)",
                         code="approval_required")
        return {**live, "max_budget": (job.approval or {}).get("max_budget")}


def create_job(db: Session, *, segments: list[dict], target_lang: str, model_ids: list, source_lang: str = "zh",
               domain_name: str = "literary", terminology: list | None = None, context: dict | None = None,
               purpose: str = "test", ref_type: str | None = None, ref_id: str | None = None, novel_id=None,
               chapter_id=None, source_revision: int | None = None, mode_policy: dict | None = None,
               params: dict | None = None, reasoning: str = "off", created_by: str | None = None,
               identity_lock: list | None = None, max_cost: float | None = None,
               max_chunk_tokens: int | None = None, fresh: bool = False) -> TranslationJob:
    if target_lang not in ("ru", "en"):
        raise ValidationFailed("target language must be ru or en (direct, independent CN -> RU and CN -> EN)")
    if source_lang != "zh":
        raise ValidationFailed("only Chinese source is supported now")
    if purpose not in ("production", "benchmark", "test"):
        raise ValidationFailed("purpose must be production, benchmark or test")
    profile = domain.get(domain_name)
    if not model_ids:
        raise ValidationFailed("give at least one model (primary first, then fallbacks)")
    models = []
    for mid in model_ids:
        m = db.get(AIModel, mid)
        if m is None:
            raise ValidationFailed(f"model {mid} not found")
        models.append(model_entry(db, m, profile, target_lang))
    segs = from_blocks(segments)
    if not any(s.text.strip() for s in segs):
        raise ValidationFailed("nothing to translate")
    terms = [t for t in (terminology or []) if t.get("source") and t.get("target")]
    lock = [{k: m.get(k) for k in ("block_id", "surface", "name", "entity_id", "variants", "declension")}
            for m in (identity_lock or []) if m.get("block_id") and m.get("surface")]
    if lock:
        lock = json.loads(json.dumps(lock, default=str))
    policy = {"max_terms": profile.max_terms, "use_terminology": True, "use_context": True,
              "compose_terminology_context": False, **(mode_policy or {})}
    top_terms = sorted(terms, key=lambda t: -len(t["source"]))[:policy["max_terms"]]
    overhead = 160 + estimate_tokens("\n".join(f"{t['source']} 翻译成 {t['target']}" for t in top_terms)) \
        + profile.max_context_tokens
    budgets = [Budget(context_window=e["context_window"], max_output_tokens=e["max_output_tokens"],
                      output_ratio=profile.output_ratio[target_lang], overhead_tokens=overhead,
                      max_chunk_tokens=max_chunk_tokens or profile.max_chunk_tokens) for e in models]
    budget = min(budgets, key=lambda b: b.source_limit())  # every fallback model must fit the same chunks
    chunks = plan_chunks(segs, budget)
    config = {"engine": ADAPTER_VERSION, "domain": {"name": profile.name, "version": profile.version},
              "source_lang": source_lang, "target_lang": target_lang, "models": models, "mode_policy": policy,
              "params": params or {}, "reasoning": reasoning, "fresh": bool(fresh),
              "max_chunk_tokens": max_chunk_tokens or profile.max_chunk_tokens, "style": profile.style.get(target_lang),
              "budget": {"source_limit": budget.source_limit(), "overhead_tokens": overhead,
                         "output_ratio": budget.output_ratio, "margin": budget.margin,
                         "context_window": budget.context_window, "max_output_tokens": budget.max_output_tokens},
              "previous_segments_as_context": profile.previous_segments_as_context,
              "max_context_tokens": profile.max_context_tokens,
              "terminology_sha256": _sha(terms), "context_sha256": _sha(context or {}),
              "identity_lock_sha256": _sha(lock),
              "glossary_version": (context or {}).get("glossary_version"),
              "knowledge_revision": (context or {}).get("knowledge_revision"),
              "limits": {"max_split_depth": MAX_SPLIT_DEPTH, "calls_per_segment": CALLS_PER_SEGMENT,
                         "calls_base": CALLS_BASE, "max_cost": max_cost}}
    job = TranslationJob(status="pending", domain=profile.name, source_lang=source_lang, target_lang=target_lang,
                         ref_type=ref_type, ref_id=ref_id, novel_id=novel_id, chapter_id=chapter_id,
                         source_revision=source_revision, source_sha256=_sha([s.as_dict() for s in segs]),
                         segments=[s.as_dict() for s in segs], config=config, config_sha256=_sha(config),
                         terminology=terms, context=context or {}, purpose=purpose, output={}, findings=[],
                         created_by=created_by, identity_lock=lock)
    db.add(job)
    db.flush()
    for c in chunks:
        db.add(TranslationChunk(job_id=job.id, seq=c.seq, segment_ids=c.ids, status="pending",
                                est_input_tokens=c.tokens, est_output_tokens=budget.expected_output(c.tokens),
                                attempts=[], result={}, findings=[], updated_at=utcnow()))
    db.flush()
    return job


# ---------------------------------------------------------------- running

class _Run:
    """State of one chunk while it is being translated (several requests, splits, fallbacks)."""

    def __init__(self, job: TranslationJob, all_segments: list[Segment], mentions: list[dict], chunk_seq: int = 0,
                 n_segments: int = 1, gate=None, scopes: dict | None = None):
        self.job, self.cfg = job, job.config
        self.gate, self.scopes = gate, dict(scopes or {})
        self.chunk_seq = chunk_seq
        lim = self.cfg.get("limits") or {}
        self.max_depth = lim.get("max_split_depth", MAX_SPLIT_DEPTH)
        self.max_calls = lim.get("calls_base", CALLS_BASE) + lim.get("calls_per_segment", CALLS_PER_SEGMENT) * n_segments
        self.max_cost = lim.get("max_cost")
        self.cost_before = float(job.cost or 0)
        self.requests = 0  # every request of this chunk, failed ones too
        self.replayed = 0
        self.by_id = {s.id: s for s in all_segments}
        self.order = [s.id for s in all_segments]
        self.mentions = mentions
        self.attempts: list[dict] = []
        self.cost = 0.0
        self.tokens_in = self.tokens_out = self.calls = self.latency = 0

    def background_text(self, first_id: str) -> str:
        """Previous source segments (Hy-MT contextual translation), bounded; deterministic from the source."""
        base = first_id.split("#")[0]
        n = self.cfg.get("previous_segments_as_context", 2)
        if base not in self.order or n <= 0:
            return ""
        i = self.order.index(base)
        prev = [self.by_id[x].text for x in self.order[max(0, i - n):i] if self.by_id[x].text.strip()]
        txt = "\n".join(prev)
        while txt and estimate_tokens(txt) > self.cfg.get("max_context_tokens", 400):
            txt = txt[len(txt) // 4:]
        return txt

    def job_view(self, entry: dict) -> dict:
        return {"source_lang": self.cfg["source_lang"], "target_lang": self.cfg["target_lang"],
                "domain": self.cfg["domain"]["name"], "template_set": entry.get("template_set"),
                "mode_policy": self.cfg.get("mode_policy"), "recommended_params": entry.get("recommended_params"),
                "sampling_params": entry.get("sampling_params"), "params": self.cfg.get("params"),
                "style": self.cfg.get("style"), "reasoning": self.cfg.get("reasoning")}

    def call(self, entry: dict, segs: list[Segment], use_cache: bool = True):
        from app.services.ai import router

        adapter = ADAPTERS[entry["adapter"]]
        context = {"background_text": self.background_text(segs[0].id),
                   "background": (self.job.context or {}).get("background")}
        est_in = sum(s.tokens for s in segs) + self.cfg["budget"]["overhead_tokens"]
        max_out = max(64, min(entry["max_output_tokens"], entry["context_window"] - est_in - 32))
        cr = adapter.build(self.job_view(entry), segs, self.job.terminology or [], context, max_out)
        cr.request.locale = self.cfg["target_lang"]
        cr.request.novel_id, cr.request.chapter_id = self.job.novel_id, self.job.chapter_id
        use_cache = use_cache and not self.cfg.get("fresh")  # Lab repeats: a new answer, never the cached one
        cr.request.use_cache = use_cache
        t0 = time.monotonic()
        req_sha = hashlib.sha256(cr.rendered.encode()).hexdigest()
        att = {"model": entry["model_name"], "provider": entry["provider"], "mode": cr.mode,
               "segments": [s.id for s in segs], "max_output_tokens": max_out, "params_sent": cr.params_sent,
               "params_dropped": cr.params_dropped, "request_sha256": req_sha, "at": utcnow().isoformat()}
        call_key = hashlib.sha256(f"{self.job.id}|{entry['model_id']}|{req_sha}|{max_out}|"
                                  f"{'cached' if use_cache else 'fresh'}".encode()).hexdigest()
        with session_scope() as db:  # answered before (worker died before the checkpoint): replay, pay nothing
            done = db.scalar(select(TranslationCall).where(TranslationCall.call_key == call_key))
            if done is not None:
                self.replayed += 1
                att.update(replayed=True, ledger_id=str(done.ledger_id) if done.ledger_id else None,
                           stop_reason=done.stop_reason, input_tokens=0, output_tokens=0, cost=0.0)
                self.attempts.append(att)
                return (AIResponse(text=done.text, input_tokens=0, output_tokens=0, model_name=done.model_name,
                                   provider_name=entry["provider"], stop_reason=done.stop_reason, cost=0.0,
                                   ledger_id=done.ledger_id, from_cache=True, is_mock=done.is_mock), att, cr)
        self.requests += 1
        live = check_entry(self.job.id, entry)  # A2/A3: frozen config, live status and approval, before every request
        if self.gate is not None:
            self.gate(entry)  # the caller's own checks (e.g. a Lab experiment's approval and lease)
        scopes = dict(self.scopes)
        if not live["is_mock"]:
            scopes[f"translation_job:{self.job.id}"] = live["max_budget"]
            cr.request.strict_budget = True
        cr.request.scope_limits = scopes
        if self.max_cost is not None:  # job cap, before every request (retries, splits and fallbacks included)
            est = (est_in * entry["price_in"] + max_out * entry["price_out"]) / 1_000_000
            if self.cost_before + self.cost + est > float(self.max_cost):
                att["error"] = "held: job cost cap"
                self.attempts.append(att)
                raise BudgetExceeded(f"job cost cap {self.max_cost} would be exceeded: spent "
                                     f"{self.cost_before + self.cost:.6f} + estimate {est:.6f}")
        try:
            resp = router.complete_with_model(entry["model_id"], cr.request, purpose=self.job.purpose,
                                              allow_disabled=self.job.purpose == "benchmark")
        except (AIHeld, BudgetExceeded):
            att["error"] = "held"
            self.attempts.append(att)
            raise
        except ProviderError as e:
            att.update(error=f"{e.code}: {str(e)[:200]}", error_type=(e.details or {}).get("error_type"))
            self.attempts.append(att)
            return None, att, cr
        self.calls += 1
        self.cost += float(resp.cost or 0)
        self.tokens_in += resp.input_tokens or 0
        self.tokens_out += resp.output_tokens or 0
        self.latency += int((time.monotonic() - t0) * 1000)
        att.update(ledger_id=str(resp.ledger_id) if resp.ledger_id else None, stop_reason=resp.stop_reason,
                   input_tokens=resp.input_tokens, output_tokens=resp.output_tokens, cost=float(resp.cost or 0),
                   is_mock=resp.is_mock, from_cache=resp.from_cache, model_reported=resp.model_name)
        self.attempts.append(att)
        with session_scope() as db:  # journal first, in its own transaction: survives a crash before the checkpoint
            if db.scalar(select(TranslationCall.id).where(TranslationCall.call_key == call_key)) is None:
                db.add(TranslationCall(job_id=self.job.id, chunk_seq=self.chunk_seq, call_key=call_key,
                                       model_name=entry["model_name"], request_sha256=req_sha, text=resp.text or "",
                                       stop_reason=(resp.stop_reason or "")[:40] or None, ledger_id=resp.ledger_id,
                                       input_tokens=resp.input_tokens or 0, output_tokens=resp.output_tokens or 0,
                                       cost=float(resp.cost or 0), is_mock=bool(resp.is_mock), created_at=utcnow()))
        return resp, att, cr

    def check(self, segs: list[Segment], out: dict) -> list[dict]:
        src = [{"block_id": s.id, "text": s.text, "kind": s.kind} for s in segs]
        ids = {s.id for s in segs}  # names are checked on whole segments (a sub-segment may not hold the name)
        ments = [m for m in self.mentions if m["block_id"] in ids]
        return quality.check_segments(src, out, self.cfg["target_lang"], ments)

    def translate(self, entry: dict, segs: list[Segment], depth: int = 0, use_cache: bool = True) -> tuple[dict, list]:
        """-> (results by segment id, findings). Splits on overflow / truncation / structure mismatch."""
        if self.requests >= self.max_calls:
            return {}, [{"block_id": s.id, "code": "call_limit", "limit": self.max_calls} for s in segs]
        resp, att, cr = self.call(entry, segs, use_cache)
        if resp is None:
            if att.get("error_type") == "context_overflow":
                if depth < self.max_depth:
                    return self.split(entry, segs, depth, "context_overflow")
                return {}, [{"block_id": s.id, "code": "context_overflow", "depth": depth} for s in segs]
            return {}, [{"block_id": s.id, "code": "provider_error", "error": att.get("error")} for s in segs]
        if (resp.stop_reason or "").lower() in TRUNCATED:
            att["truncated"] = True
            if depth < self.max_depth:
                return self.split(entry, segs, depth, "truncated")
            return {}, [{"block_id": s.id, "code": "truncated", "depth": depth} for s in segs]
        out, pf = ADAPTERS[entry["adapter"]].parse(self.job_view(entry), segs, resp.text, cr)
        if any(f["code"] == "structure_mismatch" for f in pf) and len(segs) > 1 and depth < self.max_depth:
            att["structure_mismatch"] = pf[0]
            res, fnd = {}, []
            for s in segs:  # ids are never guessed: one request per segment
                r, f = self.translate(entry, [s], depth + 1, use_cache)
                res.update(r)
                fnd += f
            return res, fnd
        findings = self.check(segs, out) + [f for f in pf if f.get("block_id")]
        return out, findings

    def split(self, entry, segs, depth, why) -> tuple[dict, list]:
        if len(segs) > 1:
            mid = len(segs) // 2
            parts = [segs[:mid], segs[mid:]]
        else:
            s = segs[0]
            sub = split_long(s, max(16, s.tokens // 2))
            if len(sub) < 2:
                return {}, [{"block_id": s.id, "code": why}]
            parts = [[x] for x in sub]
        res, fnd = {}, []
        for p in parts:
            r, f = self.translate(entry, p, depth + 1)  # every part gets its own relevant terms
            res.update(r)
            fnd += f
        return res, fnd


def _expand(job: TranslationJob, ids: list[str]) -> list[Segment]:
    """Chunk ids (may include sub-segments id#n) back to Segment objects, re-splitting deterministically."""
    base = {s["id"]: Segment(id=s["id"], text=s["text"], kind=s.get("kind", "paragraph"),
                             tokens=estimate_tokens(s["text"])) for s in job.segments}
    out = []
    limit = job.config["budget"]["source_limit"]
    cache: dict[str, dict] = {}
    for i in ids:
        if "#" not in i:
            out.append(base[i])
            continue
        b = i.split("#")[0]
        if b not in cache:
            cache[b] = {x.id: x for x in split_long(base[b], limit)}
        out.append(cache[b][i])
    return out


def _translate_chunk(run: _Run, ch: TranslationChunk) -> None:
    segs = _expand(run.job, ch.segment_ids)
    models = run.cfg["models"]
    results: dict[str, str] = {}
    findings: list[dict] = []
    pending = segs
    producer: dict[str, str] = {}
    for i, entry in enumerate(models):
        if not pending:
            break
        out, fnd = run.translate(entry, pending)
        bad = {f["block_id"] for f in quality.blocking(fnd)}
        if bad:  # one more try for each failing segment alone, same model, never from the response cache
            r2, f2 = {}, []
            for s in [s for s in pending if s.id in bad]:
                r, f = run.translate(entry, [s], 1, use_cache=False)
                r2.update(r)
                f2 += f
            bad2 = {f["block_id"] for f in quality.blocking(f2)}
            fixed = {sid for sid in r2 if sid not in bad2}
            out.update({sid: r2[sid] for sid in fixed})
            fnd = [f for f in fnd if f["block_id"] not in fixed and f["block_id"] not in r2] + f2
            for sid, t in r2.items():
                out.setdefault(sid, t)
            bad = {f["block_id"] for f in quality.blocking(fnd)}
        def owner(key: str, pend=pending) -> str | None:  # result keys may be runtime splits: id#1, id#1.2
            for s in pend:
                if key == s.id or key.startswith(s.id + ("." if "#" in s.id else "#")):
                    return s.id
            return None

        bad_owners = {owner(b) for b in bad} - {None}
        for k, t in out.items():
            o = owner(k)
            if o is not None and (o not in bad_owners or not any(owner(x) == o for x in results)):
                results[k], producer[k] = t, entry["model_name"]
        ids = {s.id for s in pending}
        findings = [f for f in findings if owner(f["block_id"], [s for s in segs if s.id in ids]) is None] + fnd
        pending = [s for s in pending if s.id in bad_owners]
        if pending and i < len(models) - 1:
            run.attempts.append({"fallback": True, "from": entry["model_name"], "to": models[i + 1]["model_name"],
                                 "segments": [s.id for s in pending], "at": utcnow().isoformat()})
    ch.result, ch.findings, ch.status = results, findings, "done"
    used = sorted(set(producer.values()))
    ch.model_name = ",".join(used)[:200] or None
    ch.provider_name = ",".join(sorted({e["provider"] for e in models if e["model_name"] in used}))[:100] or None
    modes = sorted({a["mode"] for a in run.attempts if a.get("mode") and a.get("model") in used})
    ch.mode = ",".join(modes)[:30] or None


def _claim(job_id, me: str, seconds: int) -> bool:
    """Atomic: take the job if nobody holds a live lease on it (or we already do)."""
    with session_scope() as db:
        now = utcnow()
        got = db.execute(update(TranslationJob).where(
            TranslationJob.id == job_id,
            or_(TranslationJob.lease_owner.is_(None), TranslationJob.lease_until < now, TranslationJob.lease_owner == me))
            .values(lease_owner=me, lease_until=now + timedelta(seconds=seconds)).returning(TranslationJob.id)).first()
        return got is not None


def _release(job_id, me: str) -> None:
    with session_scope() as db:
        db.execute(update(TranslationJob).where(TranslationJob.id == job_id, TranslationJob.lease_owner == me)
                   .values(lease_owner=None, lease_until=None))


def run_job(job_id, mentions: list | None = None, worker: str | None = None, lease_seconds: int = LEASE_SECONDS,
            max_cost: float | None = None, gate=None, scopes: dict | None = None) -> dict:
    """Translate pending chunks in order; commit after each (checkpoint). AIHeld / BudgetExceeded leave the job
    'held' with finished chunks kept and are re-raised so the job queue retries later. A job claimed by another
    live worker is left alone ({"status": "busy"}). max_cost: a caller's current cap (e.g. what is left of a Lab
    experiment budget), replacing the cap frozen at creation for this run only. gate: the caller's check before every
    request; scopes: the caller's cost scopes and limits (reserved atomically by the router)."""
    me = worker or uuid.uuid4().hex
    with session_scope() as db:
        job = db.get(TranslationJob, job_id)
        if job is None:
            raise ValidationFailed("translation job not found")
        if job.status in ("completed", "cancelled"):
            return summary(job)
    if not _claim(job_id, me, lease_seconds):
        return {"job_id": str(job_id), "status": "busy", "reason": "claimed by another worker"}
    try:
        with session_scope() as db:
            job = db.get(TranslationJob, job_id)
            job.status, job.started_at, job.reason = "running", job.started_at or utcnow(), None
            seq_ids = [c.id for c in db.scalars(select(TranslationChunk).where(
                TranslationChunk.job_id == job.id, TranslationChunk.status != "done").order_by(TranslationChunk.seq)).all()]
        for cid in seq_ids:
            with session_scope() as db:
                job = db.get(TranslationJob, job_id)
                ch = db.get(TranslationChunk, cid)
                if ch.status == "done":
                    continue
                segs_all = [Segment(id=s["id"], text=s["text"], kind=s.get("kind", "paragraph"),
                                    tokens=estimate_tokens(s["text"])) for s in job.segments]
                lock = mentions if mentions is not None else (job.identity_lock or [])
                run = _Run(job, segs_all, lock, chunk_seq=ch.seq, n_segments=len(ch.segment_ids), gate=gate,
                           scopes=scopes)
                if max_cost is not None:
                    run.max_cost = max_cost
                held_reason = None
                try:
                    _translate_chunk(run, ch)
                except (AIHeld, BudgetExceeded) as e:
                    held_reason = f"{type(e).__name__}: {str(e)[:300]}"
                with db.no_autoflush:
                    # checkpoint only while the lease is ours and nobody else finished this chunk meanwhile
                    ours = db.execute(update(TranslationJob).where(
                        TranslationJob.id == job_id, TranslationJob.lease_owner == me)
                        .values(lease_until=utcnow() + timedelta(seconds=lease_seconds))
                        .returning(TranslationJob.id)).first()
                    other_done = db.execute(select(TranslationChunk.status).where(TranslationChunk.id == cid)
                                            .with_for_update()).scalar() == "done"
                if not ours or other_done:
                    db.rollback()
                    return {"job_id": str(job_id), "status": "busy",
                            "reason": "lease lost" if not ours else "chunk finished by another worker"}
                ch.attempts = list(ch.attempts or []) + run.attempts
                ch.cost = float(ch.cost or 0) + run.cost
                ch.updated_at = utcnow()
                job.cost = float(job.cost or 0) + run.cost
                job.input_tokens += run.tokens_in
                job.output_tokens += run.tokens_out
                job.calls += run.calls
                job.latency_ms += run.latency
                if held_reason:
                    ch.status = "pending"  # resume here; answers so far are in the call journal
                    for k in ("result", "findings"):
                        setattr(ch, k, {} if k == "result" else [])
                    job.status, job.reason = "held", held_reason
            if held_reason:
                raise AIHeld(f"translation job held: {held_reason}", code="translation_held")
        return finish(job_id)
    finally:
        _release(job_id, me)


def finish(job_id) -> dict:
    with session_scope() as db:
        job = db.get(TranslationJob, job_id)
        chunks = db.scalars(select(TranslationChunk).where(TranslationChunk.job_id == job.id)
                            .order_by(TranslationChunk.seq)).all()
        results, findings = {}, []
        for c in chunks:
            results.update(c.result or {})
            findings += c.findings or []
        segs = [Segment(id=s["id"], text=s["text"], kind=s.get("kind", "paragraph")) for s in job.segments]
        out = assemble(segs, results)
        missing = [s.id for s in segs if s.id not in out]
        findings += [{"block_id": m, "code": "missing_block"} for m in missing
                     if not any(f["block_id"] == m and f["code"] == "missing_block" for f in findings)]
        # Character Identity Lock on whole segments: a split or a fallback model must not lose a locked name
        lock = job.identity_lock or []
        if lock:
            ids = {m["block_id"] for m in lock}
            src = [{"block_id": s.id, "text": s.text, "kind": s.kind} for s in segs if s.id in ids and s.id in out]
            have = {(f["block_id"], f.get("entity_id")) for f in findings if f["code"] in NAME_CODES}
            for f in quality.check_segments(src, out, job.target_lang, lock):
                if f["code"] in NAME_CODES and (f["block_id"], f.get("entity_id")) not in have:
                    findings.append({**f, "stage": "assembled"})
        job.output, job.findings = out, findings
        job.status = "review_required" if quality.blocking(findings) else "completed"
        job.finished_at = utcnow()
        return summary(job)


def summary(job: TranslationJob) -> dict:
    return {"job_id": str(job.id), "status": job.status, "target_lang": job.target_lang, "segments": len(job.segments),
            "translated": len(job.output or {}), "findings": len(job.findings or []),
            "blocking_findings": len(quality.blocking(job.findings or [])), "cost": round(float(job.cost or 0), 6),
            "calls": job.calls, "input_tokens": job.input_tokens, "output_tokens": job.output_tokens,
            "latency_ms": job.latency_ms, "config_sha256": job.config_sha256, "source_sha256": job.source_sha256,
            "reason": job.reason}


# ---------------------------------------------------------------- LITERARY: a novel chapter

def create_chapter_job(db: Session, chapter_id, target_lang: str, model_ids: list, purpose: str = "test",
                       created_by: str | None = None, mode_policy: dict | None = None,
                       max_cost: float | None = None) -> tuple[TranslationJob, list]:
    from app.models import SourceChapter

    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise ValidationFailed("chapter not found")
    inp = domain.chapter_inputs(db, ch, target_lang)
    job = create_job(db, segments=inp["segments"], target_lang=target_lang, model_ids=model_ids,
                     terminology=inp["terminology"], context=inp["context"], purpose=purpose, ref_type="chapter",
                     ref_id=str(ch.id), novel_id=ch.novel_id, chapter_id=ch.id, source_revision=inp["source_revision"],
                     mode_policy=mode_policy, created_by=created_by, identity_lock=inp["mentions"], max_cost=max_cost)
    return job, job.identity_lock


def save_as_draft(db: Session, job: TranslationJob, by: str = "engine"):
    """Machine output of a chapter job -> a 'draft' TranslationRevision (kept apart from the literary edit,
    which is always a later revision). Does not move the chapter's pipeline status."""
    from app.models import SourceChapter
    from app.services.translation import pipeline

    if job.ref_type != "chapter" or job.status not in ("completed", "review_required"):
        raise ValidationFailed("only a finished chapter job can be saved as a draft")
    missing = [s["id"] for s in job.segments if s["id"] not in (job.output or {})]
    if missing:  # an incomplete chapter is never stored as a translation, not even as an invalid draft
        raise ValidationFailed(f"translation incomplete: {len(missing)} segment(s) missing ({', '.join(missing[:5])})")
    blocking = quality.blocking(job.findings or [])
    if job.status == "completed" and blocking:
        raise ValidationFailed("inconsistent job: completed with blocking findings")
    ch = db.get(SourceChapter, job.chapter_id)
    if ch.current_revision != job.source_revision:
        raise ValidationFailed("the chapter source changed since this job; translate again")
    source = [{"block_id": s["id"], "text": s["text"]} for s in job.segments]
    models = sorted({c.model_name for c in db.scalars(select(TranslationChunk).where(
        TranslationChunk.job_id == job.id)).all() if c.model_name})
    r = pipeline._save(db, ch, job.target_lang, "draft", dict(job.output or {}), {}, source,
                       {"config_key": f"engine:{job.id}", "prompt_version": job.config.get("engine"),
                        "model": ",".join(models), "provider": job.config["models"][0]["provider"],
                        "is_mock": False, "cost": float(job.cost or 0), "calls": job.calls, "created_by": by,
                        "glossary_version": (job.context or {}).get("glossary_version") or 0,
                        "knowledge_revision": (job.context or {}).get("knowledge_revision") or 0},
                       blocking)  # any blocking finding -> revision status 'invalid', never 'valid'
    job.translation_revision_id = r.id
    db.flush()
    return r


def verify(job: TranslationJob) -> dict:
    """Reproducibility check: the stored snapshots still hash to what the job was configured with."""
    segs = from_blocks(job.segments)
    cfg = job.config or {}
    checks = {"config": _sha(cfg) == job.config_sha256,
              "source": _sha([s.as_dict() for s in segs]) == job.source_sha256,
              "terminology": _sha(job.terminology or []) == cfg.get("terminology_sha256"),
              "context": _sha(job.context or {}) == cfg.get("context_sha256"),
              "identity_lock": _sha(job.identity_lock or []) == cfg.get("identity_lock_sha256")}
    return {"ok": all(checks.values()), "checks": checks, "glossary_version": cfg.get("glossary_version"),
            "knowledge_revision": cfg.get("knowledge_revision"), "source_revision": job.source_revision,
            "engine": cfg.get("engine"), "domain": cfg.get("domain"),
            "models": [{k: m.get(k) for k in ("model_name", "provider", "endpoint", "template_set", "limits_basis")}
                       for m in cfg.get("models", [])]}
