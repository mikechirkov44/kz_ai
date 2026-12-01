from io import BytesIO
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.api import assistant as assistant_api
from app.domain.assistant_attachments import extract_attachment
from app.services import assistant


def test_workbook_extracts_visible_values_with_limits():
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Продажи"
    sheet.append(["Артикул", "Количество"])
    sheet.append(["00012", 0])
    sheet["A51"] = "за пределом"
    hidden = workbook.create_sheet("Скрытый")
    hidden["A1"] = "скрытое значение"
    hidden.sheet_state = "hidden"
    content = BytesIO()
    workbook.save(content)
    attachment = extract_attachment("sample.xlsx", content.getvalue())
    assert attachment["truncated"]
    assert "Лист: Продажи" in attachment["text"]
    assert "2: 00012\t0" in attachment["text"]
    assert "за пределом" not in attachment["text"]
    assert "скрытое значение" not in attachment["text"]


def test_multipart_rules_reach_answer_but_not_tool_planner(monkeypatch):
    app = FastAPI()
    app.include_router(assistant_api.router)
    db = SimpleNamespace(commit=lambda: None)
    app.dependency_overrides[assistant_api.get_db] = lambda: db
    app.dependency_overrides[assistant_api.assistant_roles] = lambda: SimpleNamespace(id="user")
    monkeypatch.setattr(assistant_api, "write_audit", lambda *args, **kwargs: None)
    monkeypatch.setattr(assistant, "get_llm_config", lambda db: SimpleNamespace(enabled=True))
    turns = []

    def complete(_config, messages, **kwargs):
        turns.append(messages)
        if len(turns) == 1:
            return '{"tools":[]}', ""
        return "В правилах указан порог 17 изделий.", ""

    monkeypatch.setattr(assistant, "complete_chat", complete)
    with TestClient(app) as client:
        payload = '{"message":"Какой порог указан в файле?","mode":"onec"}'
        response = client.post("/api/v1/assistant/ask-with-files", data={"payload": payload},
                               files={"files": ("SKILL.md", "Порог: 17 изделий".encode(), "text/markdown")})
        bad_file = client.post("/api/v1/assistant/ask-with-files", data={"payload": payload},
                               files={"files": ("broken.xlsx", b"not an archive", "application/octet-stream")})
    assert response.status_code == 200
    assert response.json()["attachments"] == [{"name": "SKILL.md", "truncated": False}]
    assert "Порог: 17 изделий" not in str(turns[0])
    assert "Порог: 17 изделий" in turns[1][1]["content"]
    assert "Порог: 17 изделий" not in turns[1][0]["content"]
    assert bad_file.status_code == 422
    assert len(turns) == 2
