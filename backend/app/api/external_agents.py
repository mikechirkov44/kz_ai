"""Admin keys and the read-only entry point for third-party agents."""

from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.constants import UserRole
from app.db import get_db
from app.deps import bearer, require_roles, write_audit
from app.models import ExternalAgent, ExternalAgentCall, User
from app.services.external_agents import (
    execute_tool,
    find_agent_by_key,
    generate_agent_key,
    hash_agent_key,
    log_call,
    mcp_handle,
    openapi_document,
    tool_specs,
)

admin_router = APIRouter(prefix="/api/v1/admin/external-agents", tags=["external-agents"])
agent_router = APIRouter(prefix="/api/v1/agent", tags=["agent"])


class AgentCreate(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    user_id: UUID


def _agent_out(agent: ExternalAgent, user: Optional[User]) -> dict[str, Any]:
    return {
        "id": str(agent.id),
        "name": agent.name,
        "active": agent.active,
        "key_prefix": agent.key_prefix,
        "user_id": str(agent.user_id),
        "user_email": user.email if user else None,
        "user_role": user.role if user else None,
        "created_at": agent.created_at.isoformat() if agent.created_at else None,
        "mcp_path": "/api/v1/agent/mcp",
        "openapi_path": "/api/v1/agent/openapi.json",
    }


def _principal(
    credentials: Optional[HTTPAuthorizationCredentials],
    db: Session,
) -> tuple[ExternalAgent, User]:
    if credentials is None:
        raise HTTPException(status_code=401, detail="Not authenticated")
    agent = find_agent_by_key(db, credentials.credentials)
    if agent is None:
        raise HTTPException(status_code=401, detail="Invalid agent key")
    user = db.get(User, agent.user_id)
    if user is None or not user.active:
        raise HTTPException(status_code=401, detail="Linked user inactive")
    return agent, user


@admin_router.get("")
def list_agents(
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict[str, Any]]:
    rows = db.scalars(select(ExternalAgent).order_by(ExternalAgent.created_at.desc())).all()
    users = {user.id: user for user in db.scalars(select(User)).all()}
    return [_agent_out(row, users.get(row.user_id)) for row in rows]


@admin_router.post("")
def create_agent(
    payload: AgentCreate,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, Any]:
    user = db.get(User, payload.user_id)
    if user is None or not user.active:
        raise HTTPException(status_code=400, detail="User not found")
    raw = generate_agent_key()
    agent = ExternalAgent(
        name=payload.name.strip(),
        user_id=user.id,
        key_hash=hash_agent_key(raw),
        key_prefix=raw[:12],
        active=True,
        created_by=actor.id,
    )
    db.add(agent)
    write_audit(
        db,
        user_id=actor.id,
        action="create_external_agent",
        entity_type="external_agent",
        entity_id=str(agent.id),
        details={"name": agent.name, "user_id": str(user.id)},
    )
    db.commit()
    db.refresh(agent)
    body = _agent_out(agent, user)
    body["api_key"] = raw
    return body


@admin_router.post("/{agent_id}/revoke")
def revoke_agent(
    agent_id: UUID,
    db: Session = Depends(get_db),
    actor: User = Depends(require_roles(UserRole.ADMIN)),
) -> dict[str, Any]:
    agent = db.get(ExternalAgent, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Not found")
    agent.active = False
    write_audit(
        db,
        user_id=actor.id,
        action="revoke_external_agent",
        entity_type="external_agent",
        entity_id=str(agent.id),
    )
    db.commit()
    user = db.get(User, agent.user_id)
    return _agent_out(agent, user)


@admin_router.get("/{agent_id}/calls")
def agent_calls(
    agent_id: UUID,
    db: Session = Depends(get_db),
    _: User = Depends(require_roles(UserRole.ADMIN)),
) -> list[dict[str, Any]]:
    rows = db.scalars(
        select(ExternalAgentCall)
        .where(ExternalAgentCall.agent_id == agent_id)
        .order_by(ExternalAgentCall.created_at.desc())
        .limit(100)
    ).all()
    return [
        {
            "id": str(row.id),
            "tool": row.tool,
            "filters": row.filters or {},
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


@agent_router.get("/openapi.json")
def agent_openapi() -> dict[str, Any]:
    return openapi_document()


@agent_router.get("/tools")
def list_tools(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _principal(credentials, db)
    return {"tools": tool_specs()}


@agent_router.post("/tools/{name}")
def call_tool(
    name: str,
    args: dict[str, Any],
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
    db: Session = Depends(get_db),
) -> Any:
    agent, user = _principal(credentials, db)
    payload = execute_tool(db, user, name, args)
    log_call(db, agent, name, args)
    return payload


@agent_router.post("/mcp")
async def mcp_endpoint(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    message = await request.json()
    if not isinstance(message, dict):
        raise HTTPException(status_code=400, detail="Expected JSON-RPC object")
    method = str(message.get("method") or "")
    agent: Optional[ExternalAgent] = None
    user: Optional[User] = None
    if method not in {"initialize", "ping", "tools/list"} and not method.startswith("notifications/"):
        agent, user = _principal(credentials, db)
    elif credentials is not None:
        try:
            agent, user = _principal(credentials, db)
        except HTTPException:
            agent, user = None, None
    result = mcp_handle(db, agent, user, message)
    return result or {"jsonrpc": "2.0"}
