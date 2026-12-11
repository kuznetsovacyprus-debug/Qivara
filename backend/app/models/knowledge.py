"""Phase 3: Novel Memory Engine / Story Intelligence (FACTORY_SPEC §5, §11; STORY_INTELLIGENCE.md).

Every row belongs to one novel. Knowledge is extracted from the authorized Chinese original; RU/EN are
localizations of the shared entities. A fact has a stable `fact_id` and revisions (one current); it records
when it becomes known to the reader (`reveal_sequence`, `reveal_block_order`) separately from when it happened
(`event_time`) and from the narrative order. Public projections use only approved, revealed facts.
"""
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.models.base import Base, Timestamps, UUIDPk

ENTITY_KINDS = ("character", "place", "faction", "technique", "realm", "artifact", "item", "currency", "title",
                "creature", "other")
REVIEW_STATUSES = ("proposed", "approved", "needs_review", "rejected", "stale", "withdrawn")
ALIAS_KINDS = ("name", "title", "nickname", "kinship", "secret_identity", "courtesy_name")


class Entity(UUIDPk, Timestamps, Base):
    __tablename__ = "entities"
    __table_args__ = (Index("ix_entities_novel", "novel_id", "kind"),)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))
    name_zh: Mapped[str] = mapped_column(String(200))  # the name the reader first meets (never a hidden one)
    pinyin: Mapped[str | None] = mapped_column(String(300))
    gender: Mapped[str] = mapped_column(String(10), default="unknown")
    first_sequence: Mapped[int] = mapped_column(Integer)
    first_block_order: Mapped[int] = mapped_column(Integer, default=0)
    first_chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="candidate")  # candidate|active|merged|rejected
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    note_zh: Mapped[str | None] = mapped_column(Text)  # internal description; never public
    origin: Mapped[str] = mapped_column(String(20), default="analysis")  # analysis|manual


class EntityAlias(UUIDPk, Base):
    __tablename__ = "entity_aliases"
    __table_args__ = (UniqueConstraint("entity_id", "alias_zh"), Index("ix_alias_novel", "novel_id", "alias_zh"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"))
    alias_zh: Mapped[str] = mapped_column(String(200))
    kind: Mapped[str] = mapped_column(String(20), default="name")
    reveal_sequence: Mapped[int] = mapped_column(Integer)
    reveal_block_order: Mapped[int] = mapped_column(Integer, default=0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    review_status: Mapped[str] = mapped_column(String(20), default="proposed")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EntityLocalization(UUIDPk, Base):
    """Name of an entity in RU/EN. `locked` names are never changed by a model (Character Identity Lock)."""

    __tablename__ = "entity_localizations"
    __table_args__ = (UniqueConstraint("entity_id", "locale", "version"),
                      Index("ix_loc_current", "entity_id", "locale", "is_current"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"))
    locale: Mapped[str] = mapped_column(String(5))
    canonical_name: Mapped[str] = mapped_column(String(300))
    variants: Mapped[list] = mapped_column(JSONB, default=list)  # allowed forms, titles, nicknames
    declension: Mapped[dict] = mapped_column(JSONB, default=dict)  # RU case forms {"gen": .., "dat": ..}
    status: Mapped[str] = mapped_column(String(10), default="proposed")  # proposed|locked
    version: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    origin: Mapped[str] = mapped_column(String(20), default="manual")  # manual|ai|rule
    approved_by: Mapped[str | None] = mapped_column(String(320))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class EntityMention(UUIDPk, Base):
    __tablename__ = "entity_mentions"
    __table_args__ = (Index("ix_mentions_chapter", "chapter_id", "source_revision"),
                      Index("ix_mentions_entity", "entity_id"))
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="SET NULL"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    source_revision: Mapped[int] = mapped_column(Integer)
    sequence: Mapped[int] = mapped_column(Integer)
    block_id: Mapped[str] = mapped_column(String(64))
    block_order: Mapped[int] = mapped_column(Integer)
    start_cp: Mapped[int] = mapped_column(Integer)  # Unicode code points, end exclusive
    end_cp: Mapped[int] = mapped_column(Integer)
    surface: Mapped[str] = mapped_column(String(200))
    resolution: Mapped[str] = mapped_column(String(20), default="auto")  # auto|manual|unresolved|ambiguous
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    stale: Mapped[bool] = mapped_column(Boolean, default=False)


class Fact(UUIDPk, Base):
    """One revision of a fact. (fact_id, revision) is unique; exactly one revision is current."""

    __tablename__ = "facts"
    __table_args__ = (UniqueConstraint("fact_id", "revision"),
                      Index("ix_facts_projection", "novel_id", "is_current", "review_status", "reveal_sequence"),
                      Index("ix_facts_subject", "subject_entity_id", "predicate"))
    fact_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), default=uuid.uuid4)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    is_current: Mapped[bool] = mapped_column(Boolean, default=True)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    subject_entity_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"))
    predicate: Mapped[str] = mapped_column(String(60))
    object_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("entities.id", ondelete="CASCADE"))
    value: Mapped[dict | None] = mapped_column(JSONB)  # typed value: {"type": "text"|"number"|"realm"|..., "zh": ..}
    is_state: Mapped[bool] = mapped_column(Boolean, default=False)  # a state that can change (level, faction, ..)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)  # secret (true identity, hidden kinship, ..)
    narrative_mode: Mapped[str] = mapped_column(String(15), default="present")  # present|flashback|rumor
    event_time: Mapped[dict | None] = mapped_column(JSONB)  # {"kind": "relative", "zh": "十年前"}
    reveal_sequence: Mapped[int] = mapped_column(Integer)
    reveal_block_order: Mapped[int] = mapped_column(Integer, default=0)
    reveal_block_id: Mapped[str | None] = mapped_column(String(64))
    valid_from_sequence: Mapped[int | None] = mapped_column(Integer)
    valid_to_sequence: Mapped[int | None] = mapped_column(Integer)
    evidence: Mapped[list] = mapped_column(JSONB, default=list)  # [{chapter_id, block_id, source_revision, sequence}]
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    review_status: Mapped[str] = mapped_column(String(20), default="proposed")
    origin: Mapped[str] = mapped_column(String(20), default="analysis")
    analysis_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    knowledge_revision: Mapped[int] = mapped_column(Integer, default=0)
    reviewed_by: Mapped[str | None] = mapped_column(String(320))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class KnowledgeState(Base):
    """Per-novel counters: knowledge revision and how far analysis has reached."""

    __tablename__ = "knowledge_states"
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"),
                                                primary_key=True)
    knowledge_revision: Mapped[int] = mapped_column(Integer, default=0)
    glossary_version: Mapped[int] = mapped_column(Integer, default=0)
    analyzed_through_sequence: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AnalysisRun(UUIDPk, Base):
    __tablename__ = "analysis_runs"
    __table_args__ = (Index("ix_analysis_runs_chapter", "chapter_id", "source_revision"),)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    chapter_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("source_chapters.id", ondelete="CASCADE"))
    intake_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    sequence: Mapped[int] = mapped_column(Integer)
    source_revision: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(20), default="running")  # running|completed|failed|needs_review
    prompt_version: Mapped[str] = mapped_column(String(40))
    model: Mapped[str | None] = mapped_column(String(200))
    is_mock: Mapped[bool] = mapped_column(Boolean, default=False)
    memory_snapshot_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    cost: Mapped[float | None] = mapped_column(Float)
    stats: Mapped[dict] = mapped_column(JSONB, default=dict)
    rejected_items: Mapped[list] = mapped_column(JSONB, default=list)  # model output that failed validation
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class MemorySnapshot(UUIDPk, Base):
    """What a task saw: knowledge revision, glossary version and the entity/fact ids visible at its position."""

    __tablename__ = "memory_snapshots"
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    through_sequence: Mapped[int] = mapped_column(Integer)
    knowledge_revision: Mapped[int] = mapped_column(Integer)
    glossary_version: Mapped[int] = mapped_column(Integer)
    entity_ids: Mapped[list] = mapped_column(JSONB, default=list)
    fact_ids: Mapped[list] = mapped_column(JSONB, default=list)
    purpose: Mapped[str] = mapped_column(String(30))  # analysis|translation_ru|translation_en
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ReviewItem(UUIDPk, Timestamps, Base):
    __tablename__ = "knowledge_review_items"
    __table_args__ = (Index("ix_review_open", "novel_id", "status"),)
    novel_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("novels.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(30))  # possible_homonym|low_confidence|contradiction|stale|new_name|ambiguous_mention
    status: Mapped[str] = mapped_column(String(15), default="open")  # open|resolved|dismissed
    entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    fact_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    chapter_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    resolution: Mapped[str | None] = mapped_column(Text)
    resolved_by: Mapped[str | None] = mapped_column(String(320))
