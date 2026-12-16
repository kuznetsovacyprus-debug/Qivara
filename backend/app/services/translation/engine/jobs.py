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
"""
import hashlib
import json
import time

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.db import session_scope
from app.core.errors import AIHeld, BudgetExceeded, ProviderError, ValidationFailed
from app.models import AIModel, AIProvider
from app.models.base import utcnow
from app.models.translation_engine import TranslationChunk, TranslationJob
from app.services.ai import families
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
TRUNCATED = ("length", "max_tokens", "max_output_tokens")


def _sha(obj) -> str:
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def model_entry(db: Session, m: AIModel, profile: domain.DomainProfile, target_lang: str) -> dict:
    p = db.get(AIProvider, m.provider_id)
    caps = capabilities.resolve(db, m)
    mt = families.is_mt(m)
    spec = families.match_spec(m.model_name, m.display_name) if mt else None
    ctx = int(capabilities.value(caps, "context_window", m.context_window or 8192))
    mo = int(capabilities.value(caps, "max_output_tokens", m.max_output_tokens or 4096))
    if mt and not m.prompt_template_set:
        raise ValidationFailed(f"{m.model_name}: MACHINE_TRANSLATION model without a prompt template set")
    return {"model_id": str(m.id), "model_name": m.model_name, "provider": p.name, "endpoint": p.base_url,
            "provider_kind": p.kind, "model_type": m.model_type, "adapter": "machine_translation" if mt else "general_llm",
            "template_set": m.prompt_template_set if mt else None, "spec_key": m.spec_key,
            "context_window": ctx, "max_output_tokens": mo,
            "capability_status": {k: caps[k]["status"] for k in ("context_window", "max_output_tokens", "sampling_params")},
            "sampling_params": capabilities.value(caps, "sampling_params"),
            "recommended_params": (spec or {}).get("recommended_params") or {},
            "system_prompt": bool(capabilities.value(caps, "system_prompt", not mt)),
            "price_in": float(m.input_price_per_mtok or 0), "price_out": float(m.output_price_per_mtok or 0)}


def create_job(db: Session, *, segments: list[dict], target_lang: str, model_ids: list, source_lang: str = "zh",
               domain_name: str = "literary", terminology: list | None = None, context: dict | None = None,
               purpose: str = "test", ref_type: str | None = None, ref_id: str | None = None, novel_id=None,
               chapter_id=None, source_revision: int | None = None, mode_policy: dict | None = None,
               params: dict | None = None, reasoning: str = "off", created_by: str | None = None) -> TranslationJob:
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
    policy = {"max_terms": profile.max_terms, "use_terminology": True, "use_context": True,
              "compose_terminology_context": False, **(mode_policy or {})}
    top_terms = sorted(terms, key=lambda t: -len(t["source"]))[:policy["max_terms"]]
    overhead = 160 + estimate_tokens("\n".join(f"{t['source']} 翻译成 {t['target']}" for t in top_terms)) \
        + profile.max_context_tokens
    budgets = [Budget(context_window=e["context_window"], max_output_tokens=e["max_output_tokens"],
                      output_ratio=profile.output_ratio[target_lang], overhead_tokens=overhead,
                      max_chunk_tokens=profile.max_chunk_tokens) for e in models]
    budget = min(budgets, key=lambda b: b.source_limit())  # every fallback model must fit the same chunks
    chunks = plan_chunks(segs, budget)
    config = {"engine": ADAPTER_VERSION, "domain": {"name": profile.name, "version": profile.version},
              "source_lang": source_lang, "target_lang": target_lang, "models": models, "mode_policy": policy,
              "params": params or {}, "reasoning": reasoning, "style": profile.style.get(target_lang),
              "budget": {"source_limit": budget.source_limit(), "overhead_tokens": overhead,
                         "output_ratio": budget.output_ratio, "margin": budget.margin,
                         "context_window": budget.context_window, "max_output_tokens": budget.max_output_tokens},
              "previous_segments_as_context": profile.previous_segments_as_context,
              "max_context_tokens": profile.max_context_tokens,
              "terminology_sha256": _sha(terms), "context_sha256": _sha(context or {})}
    job = TranslationJob(status="pending", domain=profile.name, source_lang=source_lang, target_lang=target_lang,
                         ref_type=ref_type, ref_id=ref_id, novel_id=novel_id, chapter_id=chapter_id,
                         source_revision=source_revision, source_sha256=_sha([s.as_dict() for s in segs]),
                         segments=[s.as_dict() for s in segs], config=config, config_sha256=_sha(config),
                         terminology=terms, context=context or {}, purpose=purpose, output={}, findings=[],
                         created_by=created_by)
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

    def __init__(self, job: TranslationJob, all_segments: list[Segment], mentions: list[dict]):
        self.job, self.cfg = job, job.config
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
        cr.request.use_cache = use_cache
        t0 = time.monotonic()
        att = {"model": entry["model_name"], "provider": entry["provider"], "mode": cr.mode,
               "segments": [s.id for s in segs], "max_output_tokens": max_out, "params_sent": cr.params_sent,
               "params_dropped": cr.params_dropped, "request_sha256": hashlib.sha256(cr.rendered.encode()).hexdigest(),
               "at": utcnow().isoformat()}
        try:
            resp = router.complete_with_model(entry["model_id"], cr.request, purpose=self.job.purpose)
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
        return resp, att, cr

    def check(self, segs: list[Segment], out: dict) -> list[dict]:
        src = [{"block_id": s.id, "text": s.text, "kind": s.kind} for s in segs]
        ids = {s.id for s in segs}  # names are checked on whole segments (a sub-segment may not hold the name)
        ments = [m for m in self.mentions if m["block_id"] in ids]
        return quality.check_segments(src, out, self.cfg["target_lang"], ments)

    def translate(self, entry: dict, segs: list[Segment], depth: int = 0, use_cache: bool = True) -> tuple[dict, list]:
        """-> (results by segment id, findings). Splits on overflow / truncation / structure mismatch."""
        resp, att, cr = self.call(entry, segs, use_cache)
        if resp is None:
            if att.get("error_type") == "context_overflow" and depth < MAX_SPLIT_DEPTH:
                return self.split(entry, segs, depth, "context_overflow")
            return {}, [{"block_id": s.id, "code": "provider_error", "error": att.get("error")} for s in segs]
        if (resp.stop_reason or "").lower() in TRUNCATED:
            att["truncated"] = True
            if depth < MAX_SPLIT_DEPTH:
                return self.split(entry, segs, depth, "truncated")
            return {}, [{"block_id": s.id, "code": "truncated"} for s in segs]
        out, pf = ADAPTERS[entry["adapter"]].parse(self.job_view(entry), segs, resp.text, cr)
        if any(f["code"] == "structure_mismatch" for f in pf) and len(segs) > 1:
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
            r, f = self.translate(entry, p, depth + 1)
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


def run_job(job_id, mentions: list | None = None) -> dict:
    """Translate pending chunks in order; commit after each (checkpoint). AIHeld / BudgetExceeded leave the job
    'held' with finished chunks kept and are re-raised so the job queue retries later."""
    with session_scope() as db:
        job = db.get(TranslationJob, job_id)
        if job is None:
            raise ValidationFailed("translation job not found")
        if job.status in ("completed", "cancelled"):
            return summary(job)
        job.status, job.started_at, job.reason = "running", job.started_at or utcnow(), None
        seq_ids = [c.id for c in db.scalars(select(TranslationChunk).where(
            TranslationChunk.job_id == job.id, TranslationChunk.status != "done").order_by(TranslationChunk.seq)).all()]
    for cid in seq_ids:
        with session_scope() as db:
            job = db.get(TranslationJob, job_id)
            ch = db.get(TranslationChunk, cid)
            segs_all = [Segment(id=s["id"], text=s["text"], kind=s.get("kind", "paragraph"),
                                tokens=estimate_tokens(s["text"])) for s in job.segments]
            run = _Run(job, segs_all, mentions or [])
            held_reason = None
            try:
                _translate_chunk(run, ch)
            except (AIHeld, BudgetExceeded) as e:
                held_reason = f"{type(e).__name__}: {str(e)[:300]}"
            ch.attempts = list(ch.attempts or []) + run.attempts
            ch.cost = float(ch.cost or 0) + run.cost
            ch.updated_at = utcnow()
            job.cost = float(job.cost or 0) + run.cost
            job.input_tokens += run.tokens_in
            job.output_tokens += run.tokens_out
            job.calls += run.calls
            job.latency_ms += run.latency
            if held_reason:
                ch.status = "pending"  # resume here; paid answers so far are in the ledger and response cache
                job.status, job.reason = "held", held_reason
        if held_reason:
            raise AIHeld(f"translation job held: {held_reason}", code="translation_held")
    return finish(job_id)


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
                       created_by: str | None = None, mode_policy: dict | None = None) -> tuple[TranslationJob, list]:
    from app.models import SourceChapter

    ch = db.get(SourceChapter, chapter_id)
    if ch is None:
        raise ValidationFailed("chapter not found")
    inp = domain.chapter_inputs(db, ch, target_lang)
    job = create_job(db, segments=inp["segments"], target_lang=target_lang, model_ids=model_ids,
                     terminology=inp["terminology"], context=inp["context"], purpose=purpose, ref_type="chapter",
                     ref_id=str(ch.id), novel_id=ch.novel_id, chapter_id=ch.id, source_revision=inp["source_revision"],
                     mode_policy=mode_policy, created_by=created_by)
    return job, inp["mentions"]


def save_as_draft(db: Session, job: TranslationJob, by: str = "engine"):
    """Machine output of a chapter job -> a 'draft' TranslationRevision (kept apart from the literary edit,
    which is always a later revision). Does not move the chapter's pipeline status."""
    from app.models import SourceChapter
    from app.services.translation import pipeline

    if job.ref_type != "chapter" or job.status not in ("completed", "review_required"):
        raise ValidationFailed("only a finished chapter job can be saved as a draft")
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
                       quality.blocking(job.findings or []))
    job.translation_revision_id = r.id
    db.flush()
    return r
