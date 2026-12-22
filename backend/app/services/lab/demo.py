"""Offline demo of the Translation Lab: a labelled mock provider ("lab-mock (offline)") and two small experiments
answered by deterministic [MOCK] responders in this process. No network, nothing paid. For admin walkthroughs and
screenshots only. Refused on a production installation (QF_ENV=production); its mock models are created disabled, so
they can never be chosen for a route (the Lab may still test them: purpose benchmark), and the router never lets a
mock provider answer a production route there (audit A1)."""
from decimal import Decimal

from sqlalchemy import select

from app.core.db import session_scope
from app.models import AIModel, AIProvider, LabExperiment, LabRun
from app.services.lab import datasets, experiments, mock
from app.services.translation.engine import capabilities

PROVIDER = "lab-mock (offline)"
MODELS = (("mock/hy-mt2-7b", "machine_translation", "hy-mt2", 8192), ("mock/hy-mt3-30b-a3b", "machine_translation", "hy-mt3", 8192),
          ("mock/general-llm-a", "general_llm", None, 64000), ("mock/general-llm-b", "general_llm", None, 64000),
          ("mock/editor-llm", "general_llm", None, 64000), ("mock/judge-1", "general_llm", None, 64000),
          ("mock/judge-2", "general_llm", None, 64000))


def ensure_models() -> dict:
    from app.core.config import get_settings
    from app.core.errors import ValidationFailed

    if get_settings().env == "production":
        raise ValidationFailed("lab-demo is for development and test installations only (QF_ENV=production)")
    with session_scope() as db:
        p = db.scalar(select(AIProvider).where(AIProvider.name == PROVIDER))
        if p is None:
            p = AIProvider(name=PROVIDER, kind="mock", is_mock=True, base_url="http://mock.invalid/v1",
                           extra={"note": "offline demo provider: answers are labelled [MOCK]"})
            db.add(p)
            db.flush()
        ids = {}
        for name, mtype, tset, ctx in MODELS:
            m = db.scalar(select(AIModel).where(AIModel.provider_id == p.id, AIModel.model_name == name))
            if m is None:
                m = AIModel(provider_id=p.id, model_name=name, model_type=mtype, prompt_template_set=tset,
                            input_price_per_mtok=Decimal("0.10"), output_price_per_mtok=Decimal("0.40"),
                            context_window=ctx, max_output_tokens=4096, enabled=False)
                db.add(m)
                db.flush()
                capabilities.seed_from_sources(db, m, {"context_length": ctx, "max_output_tokens": 4096}, by="lab-demo")
            ids[name] = str(m.id)
        ids["dataset"] = str(datasets.seed_reference(db).id)
        return ids


def run_demo() -> list[str]:
    mock.register()
    ids = ensure_models()
    out = []
    for lang, samples, repeats, blind in (("ru", ["xianxia", "ensemble", "dialogue"], 2, True),
                                          ("en", ["wuxia", "idioms"], 1, False)):
        cfgs = [{"key": "llm", "kind": "general_llm", "translator_id": ids["mock/general-llm-a"]},
                {"key": "mt", "kind": "machine_translation", "translator_id": ids["mock/hy-mt2-7b"]},
                {"key": "mt_edit", "kind": "mt_llm_edit", "translator_id": ids["mock/hy-mt2-7b"],
                 "editor_id": ids["mock/editor-llm"]},
                {"key": "llm_edit", "kind": "llm_llm_edit", "translator_id": ids["mock/general-llm-b"],
                 "editor_id": ids["mock/editor-llm"]}]
        with session_scope() as db:
            e = experiments.create(db, {"title": f"[MOCK demo] reference v1 → {lang.upper()}", "target_lang": lang,
                                        "dataset_id": ids["dataset"], "sample_keys": samples, "configs": cfgs,
                                        "repeats": repeats, "blind": blind,
                                        "judge_ids": [ids["mock/judge-1"], ids["mock/judge-2"]]}, by="lab-demo")
            experiments.approve(db, e, "lab-demo", None)
            eid = e.id
        experiments.run(eid)
        with session_scope() as db:
            r = db.scalar(select(LabRun).where(LabRun.experiment_id == eid, LabRun.config_key == "mt_edit"))
            experiments.review(db, r, {"accuracy": 8, "literary": 7.5, "completeness": 9, "style": 7, "terminology": 8,
                                       "cultural": 7, "dialogue": 8, "grammar": 9}, [], None, "[MOCK] editor review",
                               "lab-demo")
            out.append(str(db.get(LabExperiment, eid).id))
    return out
