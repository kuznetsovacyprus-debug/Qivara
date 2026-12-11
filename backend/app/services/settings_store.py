"""Runtime settings stored in DB (non-secret). Defaults live here, not in the DB."""
from sqlalchemy.orm import Session

from app.models import AppSetting
from app.models.base import utcnow

DEFAULTS: dict[str, object] = {
    "operating_mode": "manual",  # manual | semi_automatic | automatic
    "report_timezone": None,  # None -> QF_REPORT_TIMEZONE
    "daily_report_hour": None,
    "telegram_enabled": True,
    "monitoring_enabled": True,
    "default_chapter_fetch_concurrency": 1,
    "incomplete_chapter_ratio": 0.25,  # chapter shorter than ratio*median -> incomplete
    "min_chapter_chars": 50,  # absolute floor; relative outliers are caught by incomplete_chapter_ratio
    # Owner decision 2026-12-10: rights are treated as granted unless a work's rights record says otherwise.
    # An explicit record (pending/revoked/expired or missing locale) still blocks.
    "rights_granted_by_default": True,
    "circuit_breaker_threshold": 5,  # consecutive transient failures that open a source's circuit
    "circuit_breaker_cooldown_seconds": 900,  # first opening; doubles on each re-opening (max 24 h)
    "next_link_discovery_limit": 200,  # chapters discovered per sync by following "next chapter" links
    "estimate_chars_per_chapter": 3000,  # used for import cost estimates until real chapter lengths are known
    "test_import_chapters": 10,  # chapters in the "test_10" import mode
    "adapter_self_healing_enabled": True,  # on selector drift: pause adapter, build and test a revision
    "adapter_auto_activate": False,  # activate a revision automatically only if all checks pass (owner opt-in)
    "adapter_heal_ai_enabled": True,  # let the AI router propose a revision (still blocked if live calls are off)
    "adapter_health_check_hours": 24,  # periodic drift check per active source; 0 disables
    "adapter_post_activation_check_minutes": 5,  # health check after an automatic activation (rollback on fail)
    "diagnostic_sample_retention_days": 30,  # sanitized DOM samples kept with healing attempts
    "completed_novel_check_days": 7,
    "discovery_interval_hours": 24,  # metadata-only listings of approved sources; 0 disables
    "discovery_score_weights": {"demand": 30, "adaptation": 25, "translation_gap": 20, "catalog_fit": 15,
                                "feasibility": 10},
    "catalog_genres": ["古代言情", "古言", "言情", "宫斗", "宅斗", "仙侠", "玄幻", "重生", "穿越", "历史", "架空", "武侠",
                       "现代言情", "都市"],  # catalog fit for scoring (Chinese genre labels as sources show them)
    "drama_alert_days": [90, 30, 7],
    "story_analysis_enabled": False,  # owner switch: analyse ready chapters in reading order (paid AI task "analysis")
    "knowledge_entity_min_confidence": 0.75,  # below: candidate entity / low-confidence fact for review
    "knowledge_auto_approve": False,  # owner opt-in; hidden facts are never auto-approved
    "knowledge_auto_approve_confidence": 0.95,
    "translation_locales": ["ru", "en"],  # independent pipelines; each needs rights for its locale
    "translation_chapters_per_tick": 3,  # per novel and locale, in semi-automatic/automatic mode
    "translation_edit_enabled": True,  # literary editing pass after the draft (AI routes edit_ru / edit_en)
    "translation_repair_rounds": 2,  # block-level repair attempts before a chapter goes to review
    "glossary_auto_lock": True,  # lock model-proposed names of unambiguous entities (no open homonym/conflict review)
    "glossary_auto_lock_confidence": 0.9,  # minimum entity confidence for automatic locking
    "ai_active_profile": None,  # economy | balanced | premium, set when a profile is applied
    "ai_last_availability": None,  # last free availability check (model lists), no secrets
    # ---- Qivara Core: adaptation matching (Factory <-> Drama)
    "matching_auto_confirm_threshold": 0.9,  # auto-confirm only with strong evidence AND confidence >= this
    "matching_candidate_threshold": 0.35,  # below: no link is recorded
    "matching_ai_enabled": True,  # AI extraction from source text (route adaptation_matching; kill switch applies)
    "matching_ai_daily_cost_limit": 1.0,  # in the AI route's currency
    "matching_ai_monthly_cost_limit": 15.0,
    "matching_daily_search_limit": 300,  # metadata/search API queries per UTC day (cache hits are free)
    "matching_monthly_search_limit": 5000,
    "matching_cache_days": 30,
    "metadata_adapters": {},  # {"wikidata": {"enabled": true}, "web_search": {"enabled": false}}
    "matching_query_templates": {
        "drama": ["{title} 原著小说", "{title} 改编自", "{title} 原著作者", "{title} 根据小说改编"],
        "novel": ["{title} 影视化", "{title} 电视剧", "{title} 短剧"],
    },
    "factory_auto_candidates": True,  # a drama's missing source novel becomes a Factory discovery candidate
    "drama_auto_import": True,  # a confident missing adaptation (aired/airing) is imported unpublished for review
    "translation_priority_weights": {"drama_popularity": 20, "card_views": 10, "searches": 10, "favorites": 10,
                                     "novel_clicks": 10, "premiere_proximity": 15, "interest_growth": 10,
                                     "announced_adaptation": 5, "missing_translation": 10},
    "translation_priority_half_values": {"drama_popularity": 50, "card_views": 500, "searches": 100,
                                         "favorites": 50, "novel_clicks": 50},
    "public_drama_url_template": "/drama/{drama_id}",  # site link for "Watch Drama" (published dramas only)
}


def get(db: Session, key: str):
    row = db.get(AppSetting, key)
    if row is not None:
        return row.value.get("v")
    return DEFAULTS.get(key)


def all_settings(db: Session) -> dict:
    out = dict(DEFAULTS)
    for row in db.query(AppSetting).all():
        out[row.key] = row.value.get("v")
    return out


def set_value(db: Session, key: str, value, by: str | None) -> None:
    if key not in DEFAULTS:
        raise KeyError(key)
    row = db.get(AppSetting, key)
    if row is None:
        row = AppSetting(key=key, value={"v": value})
        db.add(row)
    row.value = {"v": value}
    row.updated_at = utcnow()
    row.updated_by = by
