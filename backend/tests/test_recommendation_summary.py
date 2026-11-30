from contextlib import nullcontext
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app.schemas import RecommendationItem, RecommendationsResponse
from app.services import recommendation_summary as summaries
from app.services.llm_settings import LlmConfig


def test_summary_is_reused_only_for_the_same_owner_and_inputs(monkeypatch):
    class Cache(dict):
        def setex(self, key, ttl, value):
            self[key] = value

        def lock(self, key, **options):
            return nullcontext()

    cache = Cache()
    monkeypatch.setattr(summaries, "_redis", lambda: nullcontext(cache))
    calls = []

    def complete(config, messages, **kwargs):
        calls.append(messages)
        return '{"headline":"Сверьте остатки","situation":"Проверьте данные."}', ""

    monkeypatch.setattr(summaries, "complete_chat", complete)
    config = LlmConfig(True, "https://example.test/v1", "test", "test", 10)
    owner = uuid4()
    report = RecommendationsResponse(
        generated_at=datetime.now(timezone.utc),
        items=[RecommendationItem(type="illiquid", severity="high", message="Сверьте остаток")],
    )
    snapshot = summaries.prepare_summary(report, owner)
    first = summaries.recommendation_summary(snapshot, owner, config)
    assert first["llm_status"] == "ok"
    assert summaries.recommendation_summary(snapshot, owner, config) == first
    with pytest.raises(HTTPException) as exc:
        summaries.recommendation_summary(snapshot, uuid4(), config)
    assert exc.value.status_code == 404
    assert len(calls) == 1

    report.items.append(report.items[0])
    new_snapshot = summaries.prepare_summary(report, owner)
    assert new_snapshot != snapshot
    summaries.recommendation_summary(new_snapshot, owner, config)
    assert len(calls) == 2
