"""Prepare and reuse the short AI summary independently of recommendation cards."""

import hashlib
import json
from uuid import UUID

from fastapi import HTTPException
from redis import Redis
from redis.exceptions import LockError, RedisError

from app.config import settings
from app.domain.llm_enrich import (
    build_llm_digest,
    build_report_enrich_messages,
    llm_report_is_useful,
    parse_llm_report,
)
from app.schemas import RecommendationsResponse
from app.services.llm_client import complete_chat
from app.services.llm_settings import LlmConfig

SUMMARY_TTL = 15 * 60


def _redis() -> Redis:
    return Redis.from_url(settings.redis_url, socket_connect_timeout=0.5, socket_timeout=1)


def _fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def prepare_summary(report: RecommendationsResponse, owner: UUID) -> str | None:
    messages = build_report_enrich_messages(build_llm_digest([
        item.model_dump() for item in report.items
    ]))
    payload = json.dumps(messages, ensure_ascii=False, sort_keys=True)
    snapshot = _fingerprint(payload)
    try:
        with _redis() as cache:
            cache.setex(f"kz:recommendations:input:{owner}:{snapshot}", SUMMARY_TTL, payload)
        return snapshot
    except RedisError:
        return None


def recommendation_summary(snapshot: str, owner: UUID, config: LlmConfig) -> dict:
    if not config.enabled:
        return {"llm_status": "off"}
    provider = _fingerprint(json.dumps([config.base_url, config.model, config.api_key]))
    key = f"kz:recommendations:summary:{owner}:{snapshot}:{provider}"
    try:
        with _redis() as cache:
            payload = cache.get(f"kz:recommendations:input:{owner}:{snapshot}")
            if payload is None:
                raise HTTPException(404, "Список устарел. Обновите рекомендации.")
            cached = cache.get(key)
            if cached is not None:
                return json.loads(cached)
            # Recheck after acquiring the lock so simultaneous tabs share one model call.
            with cache.lock(key + ":lock", timeout=60, blocking_timeout=28, sleep=0.25):
                cached = cache.get(key)
                if cached is not None:
                    return json.loads(cached)
                raw, error = complete_chat(
                    config, json.loads(payload), max_tokens=1200, temperature=0.2, timeout=25,
                    retry_empty_at_tokens=2800,
                )
                report = parse_llm_report(raw)
                if not llm_report_is_useful(report):
                    return {"llm_status": "error", "llm_error": error or "Модель не вернула сводку"}
                response = {
                    "llm_status": "ok",
                    "summary": report["situation"] or report["headline"],
                    "llm_report": report,
                }
                cache.setex(key, SUMMARY_TTL, json.dumps(response, ensure_ascii=False))
                return response
    except LockError as exc:
        raise HTTPException(503, "Сводка ещё формируется. Попробуйте позже.") from exc
    except RedisError as exc:
        raise HTTPException(503, "Сводка ИИ временно недоступна.") from exc
