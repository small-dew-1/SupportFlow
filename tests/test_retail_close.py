"""固定前缀和确定性收尾的契约测试。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from anthropic.types import TextBlock

from retail.confirmation_reply import confirmation_reply
from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime


def reply(request="Return item #W123", text="Yes", result=None, scope=None):
    op = dict(kind="return", op_id="op", args=dict(order_id="#W123", item_ids=["a"]))
    receipt = dict(kind="return", op_id="op", order_id="#W123", action_status="executed", success=True)
    receipt.update(result or {})
    return confirmation_reply(text, [dict(role="user", content=request)], op, receipt, scope)


@pytest.mark.parametrize("request_text", [
    "Return #W123 and cancel #W567", "Return item #W123, what is my balance?",
    "Return item #W123 and #W456", "退货，同时查询物流", "I need help",
])
def test_other_requests_require_model(request_text):
    assert not reply(request_text)


def test_verified_receipt_only():
    assert "#W123" in reply()
    assert "已提交退货申请" in reply("请退货", "确认")
    assert not reply(text="yes, but change the address")
    assert not reply(scope="partial")
    for change in (dict(success=False), dict(kind="cancel"), dict(order_id="#W9"),
                   dict(op_id="other"), dict(action_status="pending_confirmation")):
        assert not reply(result=change)


@pytest.mark.asyncio
async def test_prefix_stable_across_turns(tmp_path):
    store = RetailStore.open_service(tmp_path / "retail.db", language="en")
    create = AsyncMock(return_value=SimpleNamespace(content=[TextBlock(type="text", text="OK")]))
    runtime = RetailRuntime(store, SimpleNamespace(messages=SimpleNamespace(create=create)), "test")
    await runtime.handle_turn("first", "u", "c")
    await runtime.handle_turn("second", "u", "c", task_scope="private-task-777")
    a, b = [c.kwargs for c in create.await_args_list]
    assert a["system"] == b["system"] and a["tools"] == b["tools"]
    assert "private-task-777" not in b["system"]
    assert json.loads(b["messages"][-1]["content"])["assigned_subtask"] == "private-task-777"
    assert b["messages"][0]["content"] == "first"

