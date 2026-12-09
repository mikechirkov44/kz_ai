"""Read-only tools and API keys for third-party agents."""

from __future__ import annotations

import hashlib
import secrets
from datetime import date
from typing import Any, Optional
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.catalogs import list_counterparties_catalog, list_nomenclature
from app.api.documents import list_realizations
from app.api.reports import dwell_heatmap, turnover_report
from app.models import ExternalAgent, ExternalAgentCall, User
from app.services.assistant import ask_assistant
from app.services.quarterly_results import build_quarterly_results
from app.services.scope import resolve_allowed_counterparties

KEY_PREFIX = "kza_"
MAX_PAGE = 50

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "list_counterparties",
        "description": "Контрагенты, видимые роли ключа. Поиск по имени.",
        "parameters": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Часть названия"},
                "page": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "list_nomenclature",
        "description": "Номенклатура. Поиск по артикулу или названию.",
        "parameters": {
            "type": "object",
            "properties": {
                "q": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "list_documents",
        "description": "Реализации за период. Даты в формате YYYY-MM-DD.",
        "parameters": {
            "type": "object",
            "properties": {
                "date_from": {"type": "string"},
                "date_to": {"type": "string"},
                "q": {"type": "string"},
                "page": {"type": "integer", "minimum": 1},
            },
        },
    },
    {
        "name": "turnover",
        "description": "Обороты за месяц. view: main, lts, counterparty, wear_type, metal_color.",
        "parameters": {
            "type": "object",
            "required": ["year", "month"],
            "properties": {
                "year": {"type": "integer"},
                "month": {"type": "integer", "minimum": 1, "maximum": 12},
                "view": {"type": "string"},
            },
        },
    },
    {
        "name": "quarterly_results",
        "description": "Квартальные итоги по клиентам, видимым роли ключа.",
        "parameters": {
            "type": "object",
            "required": ["year", "quarter"],
            "properties": {
                "year": {"type": "integer"},
                "quarter": {"type": "integer", "minimum": 1, "maximum": 4},
            },
        },
    },
    {
        "name": "dwell_heatmap",
        "description": "Тепловая карта залеживания в пределах видимых контрагентов.",
        "parameters": {"type": "object", "properties": {}},
    },
    {
        "name": "ask_data",
        "description": "Короткий ответ по уже посчитанным данным сервиса. Без записи и без SQL.",
        "parameters": {
            "type": "object",
            "required": ["question"],
            "properties": {"question": {"type": "string"}},
        },
    },
]

_TOOL_NAMES = {spec["name"] for spec in TOOL_SPECS}
_HIDDEN_FILTER_KEYS = {"question"}


def hash_agent_key(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def generate_agent_key() -> str:
    return KEY_PREFIX + secrets.token_urlsafe(32)


def tool_specs() -> list[dict[str, Any]]:
    return TOOL_SPECS


def find_agent_by_key(db: Session, raw_key: str) -> Optional[ExternalAgent]:
    token = (raw_key or "").strip()
    if not token.startswith(KEY_PREFIX):
        return None
    digest = hash_agent_key(token)
    agent = db.scalar(select(ExternalAgent).where(ExternalAgent.key_hash == digest))
    if agent is None or not agent.active:
        return None
    return agent


def _page(args: dict[str, Any]) -> int:
    try:
        page = int(args.get("page") or 1)
    except (TypeError, ValueError):
        page = 1
    return max(1, page)


def _parse_date(value: object) -> Optional[date]:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def _jsonable(payload: Any) -> Any:
    if hasattr(payload, "model_dump"):
        return payload.model_dump(mode="json")
    return payload


def _filters(tool: str, args: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in args.items() if key not in _HIDDEN_FILTER_KEYS and value not in (None, "")}


def log_call(db: Session, agent: ExternalAgent, tool: str, args: dict[str, Any]) -> None:
    db.add(ExternalAgentCall(agent_id=agent.id, tool=tool, filters=_filters(tool, args)))
    db.commit()


def execute_tool(db: Session, user: User, name: str, args: dict[str, Any]) -> Any:
    if name not in _TOOL_NAMES:
        raise HTTPException(status_code=400, detail="Unknown tool")
    args = args or {}
    page = _page(args)
    if name == "list_counterparties":
        return list_counterparties_catalog(
            q=args.get("q"), page=page, page_size=MAX_PAGE, db=db, user=user
        )
    if name == "list_nomenclature":
        return list_nomenclature(q=args.get("q"), page=page, page_size=MAX_PAGE, db=db, _=user)
    if name == "list_documents":
        return list_realizations(
            date_from=_parse_date(args.get("date_from")),
            date_to=_parse_date(args.get("date_to")),
            q=args.get("q"),
            page=page,
            page_size=MAX_PAGE,
            db=db,
            user=user,
        )
    if name == "turnover":
        view = str(args.get("view") or "main")
        if view not in {"main", "lts", "counterparty", "wear_type", "metal_color"}:
            raise HTTPException(status_code=400, detail="Unknown view")
        return _jsonable(
            turnover_report(
                view=view,
                year=int(args["year"]),
                month=int(args["month"]),
                db=db,
                user=user,
            )
        )
    if name == "quarterly_results":
        quarter = int(args["quarter"])
        if quarter not in {1, 2, 3, 4}:
            raise HTTPException(status_code=400, detail="Unknown quarter")
        return build_quarterly_results(
            db,
            year=int(args["year"]),
            quarter=quarter,
            allowed_ids=resolve_allowed_counterparties(db, user),
        )
    if name == "dwell_heatmap":
        return dwell_heatmap(db=db, user=user)
    question = str(args.get("question") or "").strip()
    if not question:
        raise HTTPException(status_code=400, detail="question is required")
    result = ask_assistant(db, user, question)
    return {"answer": result.get("answer"), "error": result.get("error"), "facts": result.get("facts")}


def openapi_document() -> dict[str, Any]:
    paths: dict[str, Any] = {}
    for spec in TOOL_SPECS:
        paths[f"/api/v1/agent/tools/{spec['name']}"] = {
            "post": {
                "operationId": spec["name"],
                "summary": spec["description"],
                "security": [{"bearer": []}],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": spec["parameters"]}},
                },
                "responses": {"200": {"description": "Данные в пределах роли ключа"}},
            }
        }
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "KZ AI agent tools",
            "version": "1.0.0",
            "description": "Только чтение. Ключ передаётся как Authorization: Bearer.",
        },
        "paths": paths,
        "components": {
            "securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}
        },
    }


def mcp_handle(db: Session, agent: Optional[ExternalAgent], user: Optional[User], message: dict[str, Any]) -> Optional[dict[str, Any]]:
    method = str(message.get("method") or "")
    msg_id = message.get("id")
    if method.startswith("notifications/"):
        return None
    if method == "initialize":
        return _rpc(msg_id, {"protocolVersion": "2024-11-05", "capabilities": {"tools": {}}, "serverInfo": {"name": "kz-ai", "version": "1.0.0"}})
    if method == "tools/list":
        return _rpc(
            msg_id,
            {
                "tools": [
                    {
                        "name": spec["name"],
                        "description": spec["description"],
                        "inputSchema": spec["parameters"],
                    }
                    for spec in TOOL_SPECS
                ]
            },
        )
    if method == "tools/call":
        if agent is None or user is None:
            return _rpc_error(msg_id, "Unauthorized")
        params = message.get("params") or {}
        name = str(params.get("name") or "")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _rpc_error(msg_id, "arguments must be an object")
        try:
            payload = execute_tool(db, user, name, arguments)
            log_call(db, agent, name, arguments)
        except HTTPException as exc:
            return _rpc_error(msg_id, str(exc.detail))
        except (KeyError, TypeError, ValueError) as exc:
            return _rpc_error(msg_id, str(exc) or "Invalid arguments")
        return _rpc(msg_id, {"content": [{"type": "text", "text": _dump(payload)}], "isError": False})
    if method == "ping":
        return _rpc(msg_id, {})
    return _rpc_error(msg_id, "Unknown method")


def _dump(payload: Any) -> str:
    import json

    return json.dumps(_jsonable(payload), ensure_ascii=False, default=str)


def _rpc(msg_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def _rpc_error(msg_id: Any, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32000, "message": message}}
