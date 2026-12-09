from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.services.external_agents import (
    KEY_PREFIX,
    execute_tool,
    generate_agent_key,
    hash_agent_key,
    mcp_handle,
    openapi_document,
    tool_specs,
)


def test_agent_key_is_hashed_and_prefixed():
    raw = generate_agent_key()
    assert raw.startswith(KEY_PREFIX)
    assert hash_agent_key(raw) != raw
    assert len(hash_agent_key(raw)) == 64


def test_tool_catalog_is_read_only():
    names = [spec["name"] for spec in tool_specs()]
    assert names == [
        "list_counterparties",
        "list_nomenclature",
        "list_documents",
        "turnover",
        "quarterly_results",
        "dwell_heatmap",
        "ask_data",
    ]
    document = openapi_document()
    assert set(document["paths"]) == {f"/api/v1/agent/tools/{name}" for name in names}
    assert document["components"]["securitySchemes"]["bearer"]["scheme"] == "bearer"


def test_unknown_tool_is_rejected():
    with pytest.raises(HTTPException) as caught:
        execute_tool(SimpleNamespace(), SimpleNamespace(), "delete_rows", {})
    assert caught.value.status_code == 400


def test_mcp_lists_tools_without_calling_data():
    reply = mcp_handle(SimpleNamespace(), None, None, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert reply["id"] == 2
    assert len(reply["result"]["tools"]) == 7


def test_mcp_call_requires_a_key():
    reply = mcp_handle(
        SimpleNamespace(),
        None,
        None,
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "dwell_heatmap", "arguments": {}}},
    )
    assert reply["error"]["message"] == "Unauthorized"


def test_mcp_notification_has_no_body():
    assert mcp_handle(SimpleNamespace(), None, None, {"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
