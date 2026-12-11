"""V3 merge (migration 0017): a Factory content cluster IS a Core registry work (one canonical_work_id)."""
from datetime import date

import httpx
from sqlalchemy import select

from app.core.db import session_scope
from app.models import ContentCluster, DiscoveryCandidate, DramaAdaptation
from app.models.base import utcnow
from app.models.qcore import Work
from app.services.adaptation import clusters, integration
from app.services.qcore import registry
from tests.conftest import run_jobs
from tests.test_adaptation import MockDrama, drama, drama_env, ev, signed  # noqa: F401  (fixture)


def test_cluster_id_is_the_canonical_work_id(client, drama_env):  # noqa: F811
    integration.set_transport(httpx.MockTransport(MockDrama([])))
    p = drama("d-reg", "逐玉", en="The Jade", status="airing", premiere=date.today().isoformat(),
              source_claim={"novel_title_zh": "逐玉", "author_zh": "团子来袭", "platform": "jjwxc"})
    assert signed(client, ev("drama.upserted", p)).status_code == 202
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-reg"))
        c = db.get(ContentCluster, d.cluster_id)
        w = db.get(Work, c.id)
        assert w is not None and w.merged_into_id is None  # same id in Factory and in the Core registry
        cand = db.get(DiscoveryCandidate, c.candidate_id)
        assert registry.ensure_work_for_candidate(db, cand).id == c.id  # Core resolves the candidate to it
        assert db.query(Work).filter(Work.candidate_id == cand.id).count() == 1


def test_provisional_cluster_gets_a_work_and_keeps_its_id_when_identified(client, drama_env):  # noqa: F811
    integration.set_transport(httpx.MockTransport(MockDrama([])))
    assert signed(client, ev("drama.upserted", drama("d-prov", "某剧", en="Some Drama"))).status_code == 202
    run_jobs()
    with session_scope() as db:
        d = db.scalar(select(DramaAdaptation).where(DramaAdaptation.external_ref == "d-prov"))
        if d.cluster_id is None:  # no cluster before identification is also valid
            c, _ = clusters.ensure(db, drama=d)
        else:
            c = db.get(ContentCluster, d.cluster_id)
        cid = c.id
        assert db.get(Work, cid) is not None
        cand = DiscoveryCandidate(dedup_key="test:某剧原著", title_zh="某剧原著", author_zh="某作者", origin="drama:test",
                                 aliases=[], genres=[], first_seen_at=utcnow(), last_seen_at=utcnow())
        db.add(cand)
        db.flush()
        c2, created = clusters.ensure(db, candidate=cand, drama=d)
        assert c2.id == cid and not created  # the work keeps its id (no re-keying of illustrations or editions)
        live = db.get(Work, cid)
        assert live.candidate_id == cand.id and live.merged_into_id is None
