"""真实 SQLite、模拟模型验证零售角色的授权边界和模型视图。"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from anthropic.types import TextBlock, ToolUseBlock

from agents.agent_orchestrator import OrderAgent, Request
from agents.task_planner import TaskPlanner
from retail.context_projection import history_json, model_json, project
from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime
from retail.tool_gateway import RetailToolGateway


@pytest.fixture
def runtime(tmp_path):
    store = RetailStore.open_service(tmp_path / "retail.db", language="en")
    return RetailRuntime(store, SimpleNamespace(messages=SimpleNamespace(create=AsyncMock())), "test")


EMAIL = {"email": "sofia.rossi2645@example.com"}
FIND = "find_user_id_by_email"
ORDER = {"order_id": "#W5918442"}
GET = "get_order_details"


def test_shared_identity_and_isolation(runtime):
    def query(owner="u", conv="c", account=None):
        return runtime.dispatch(GET, ORDER, owner, conv, "", account, role="order")
    assert query()["error_code"] == "IDENTITY_REQUIRED"
    assert runtime.dispatch(FIND, EMAIL, "u", "c", "")["success"]
    assert query()["order"]["order_id"] == ORDER["order_id"]
    assert query(account="other")["error_code"] == "PERMISSION_DENIED"
    assert not query(owner="other")["success"]
    assert not query(conv="other")["success"]
    assert runtime.dispatch(GET, {"order_id": "#W4817420"}, "u", "c", "")["error_code"] == "ORDER_NOT_FOUND"
    assert runtime.dispatch(GET, {**ORDER, "user_id": "other"}, "u", "c", "")["error_code"] == "INVALID_ARGUMENTS"


def test_project_preserves_variants_and_order_fields(runtime):
    uid = runtime.dispatch(FIND, EMAIL, "u", "c", "", role="order")["user_id"]
    result = runtime.dispatch("get_user_details", {"user_id": uid}, "u", "c", "")
    raw = model_json(result)
    view = project("get_user_details", result)
    assert model_json(result) == raw
    for src, dest in zip(result["owned_orders"], view["owned_orders"], strict=True):
        assert view["addresses_by_index"][dest["address_index"]] == src["address"]
        assert dest["items"] == src["items"]
    for pid in runtime.store.business_snapshot()["products"]:
        result = runtime.dispatch("get_product_details", {"product_id": pid}, "u", "c", "")
        view = project("get_product_details", result)
        assert len(model_json(view)) < len(model_json(result))
        product = view["product"]
        assert len(product["variants"]) == len(result["product"]["variants"])
        for row in product["variants"]:
            item = result["product"]["variants"][row[0]]
            assert row[1:3] == [item["price"], item["available"]]
            assert dict(zip(product["columns"][3:], row[3:])) == item["options"]
    fact = {"name": "get_product_details", "result": result}
    assert json.loads(history_json([fact, fact], len(model_json(fact))))[-1]["result"] == view


def reply(n, name=None, args=None):
    block = (ToolUseBlock(id=str(n), type="tool_use", name=name, input=args) if name else
             TextBlock(type="text", text="Done."))
    return SimpleNamespace(content=[block])


@pytest.mark.asyncio
async def test_order_loop_does_not_retry_until_identity_changes(runtime, monkeypatch):
    create = runtime.client.messages.create
    create.side_effect = [reply(1, GET, ORDER), reply(2, GET, ORDER), reply(3, FIND, EMAIL),
                          reply(4, GET, ORDER), reply(5)]
    from unittest.mock import Mock
    dispatch = Mock(wraps=runtime.dispatch)
    monkeypatch.setattr(runtime, "dispatch", dispatch)
    agent = OrderAgent(runtime.client, "test")
    res = await agent.handle(Request("order status", "u", "c", retail_runtime=runtime))
    assert res.tools_used == [GET, FIND]
    assert dispatch.call_count == 3
    assert {t["name"] for t in create.call_args.kwargs["tools"]} == RetailToolGateway.READ_TOOLS
    assert runtime.dispatch(GET, ORDER, "u", "c", "")["success"]


@pytest.mark.asyncio
async def test_order_cannot_commit_even_with_confirmed_draft(runtime):
    store = runtime.store
    turn = store.begin_turn("u", "c")
    runtime.dispatch(FIND, EMAIL, "u", "c", "")
    name = "cancel_pending_order"
    args = dict(**ORDER, reason="no longer needed")
    op = runtime.dispatch(name, args, "u", "c", "cancel")
    store.mark_pending_displayed("u", "c", op["op_id"], turn, True)
    before = store.business_snapshot()
    runtime.client.messages.create.side_effect = [reply(1, name, args), reply(2)]
    _, calls = await runtime.handle_turn("yes", "u", "c", order_only=True, expected_operation=op["op_id"])
    assert len(calls) == 1 and calls[0]["result"]["error_code"] == "PERMISSION_DENIED"
    assert store.business_snapshot() == before


@pytest.mark.parametrize("msg", ["I don't remember my email.", "Sure, it's 98178.", "姓名 王明 邮编 12345"])
def test_identity_resume_only_while_waiting(msg):
    assert TaskPlanner.retail_plan(msg, {"returns_waiting": "identity"}).source == "continuation"
    assert TaskPlanner.retail_plan(msg, {}) is None
    assert TaskPlanner.retail_plan("登录报错，我的邮箱是a@example.com", {"returns_waiting": "identity"}) is None
