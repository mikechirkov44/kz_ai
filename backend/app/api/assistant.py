"""Natural-language questions over scoped analytics."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import BaseModel, Field, ValidationError
from sqlalchemy.orm import Session

from app.constants import UserRole
from app.db import get_db
from app.deps import require_roles, write_audit
from app.domain.assistant_attachments import MAX_FILE_BYTES, MAX_FILES, extract_attachment
from app.models import User
from app.services.assistant import ask_assistant

router = APIRouter(prefix="/api/v1/assistant", tags=["assistant"])
assistant_roles = require_roles(UserRole.ADMIN, UserRole.MANAGER, UserRole.ANALYTIC, UserRole.REGIONAL_DIRECTOR)


class AssistantTurn(BaseModel):
    role: str
    content: str


class AssistantAskIn(BaseModel):
    message: str = Field(min_length=1, max_length=2000)
    history: list[AssistantTurn] = Field(default_factory=list, max_length=8)
    mode: Literal["service", "onec"] = "service"


@router.post("/ask")
def assistant_ask(
    body: AssistantAskIn,
    db: Session = Depends(get_db),
    user: User = Depends(assistant_roles),
) -> dict:
    return _ask(body, db, user)


@router.post("/ask-with-files")
def assistant_ask_with_files(
    payload: str = Form(...),
    files: list[UploadFile] = File(...),
    db: Session = Depends(get_db),
    user: User = Depends(assistant_roles),
) -> dict:
    try:
        body = AssistantAskIn.model_validate_json(payload)
    except ValidationError as exc:
        raise HTTPException(422, "Проверьте вопрос и параметры запроса.") from exc
    if not 1 <= len(files) <= MAX_FILES:
        raise HTTPException(422, "Можно прикрепить до трёх файлов.")
    attachments = []
    for file in files:
        try:
            attachments.append(extract_attachment(file.filename or "", file.file.read(MAX_FILE_BYTES + 1)))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
    return _ask(body, db, user, attachments)


def _ask(body: AssistantAskIn, db: Session, user: User, attachments: list[dict] | None = None) -> dict:
    result = ask_assistant(
        db,
        user,
        body.message,
        [item.model_dump() for item in body.history],
        mode=body.mode,
        attachments=attachments,
    )
    write_audit(
        db,
        user_id=user.id,
        action="assistant_ask",
        details={"mode": body.mode, "tools": [item.get("name") for item in result.get("tools") or []]},
    )
    db.commit()
    return result
