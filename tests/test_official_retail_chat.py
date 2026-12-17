"""使用真实零售数据库、HTTP 和模拟模型验证跨轮提交与回执复用。"""
import json
import os
from pathlib import Path
from types import SimpleNamespace

from anthropic.types import TextBlock, ToolUseBlock
import pytest

import api.main as api
from agents.agent_orchestrator import ReturnsAgent
from agents.task_planner import TaskPlanner, AgentType
from retail.retail_store import RetailStore
from retail.runtime import RetailRuntime
from test_chat_reliability import services


@pytest.mark.asyncio
async def test_retail_api_confirm_and_retry(services, monkeypatch, tmp_path):
    path = os.getenv("TAU_RETAIL_TEST_SEED")
    if not path:
        pytest.skip("提供 TAU_RETAIL_TEST_SEED 可运行官方数据集接口契约")
    seed = json.loads(Path(path).read_text(encoding="utf8"))
    order = next(order for order in seed["orders"].values() if order["status"] == "delivered")
    user = seed["users"][order["user_id"]]
    args = dict(order_id=order["order_id"], item_ids=[order["items"][0]["item_id"]],
                payment_method_id=order["payment_history"][0]["payment_method_id"])
    name = "return_delivered_order_items"
    _, orch, model, http = services
    orch._pool[AgentType.RETURNS] = [ReturnsAgent(model, "test")]
    orch._intent_recognizer.client, orch._intent_recognizer.model = model, "test"
    orch._planner = TaskPlanner(orch._intent_recognizer)
    database = tmp_path / "retail.db"
    RetailStore(database, path)
    store = RetailStore(database, language="en")
    monkeypatch.setattr(api, "_retail", RetailRuntime(store, model, "test"))
    def tool(i, name, args):
        return SimpleNamespace(content=[ToolUseBlock(id=str(i), type="tool_use", name=name, input=args)])
    def plan(i, intent, role, question):
        return tool(i, "submit_task_plan", {"tasks": [dict(task_id="t1", question=question, intent=intent,
                    agent=role, expected_output="回答用户", confidence=0.99)]})
    def answer(text):
        return SimpleNamespace(content=[TextBlock(type="text", text=text)], stop_reason="end_turn")
    model.messages.create.side_effect = [
        answer("Please provide your email."),
        tool(1, "find_user_id_by_email", {"email": user["email"]}), tool(2, name, args),
        plan(9, "technical_login", "technical", "登录 401"), answer("请重新登录。")]
    async def chat(message, request):
        response = await http.post("/chat", json=dict(message=message, client_request_id=request,
                                   conv_id="test-retail", user_id="test-client"))
        assert response.status_code == 200, response.text
        return response.json()
    first = await chat("我想退掉上次买的商品", "start")
    assert first["primary_agent"] == "returns" and first["planning_source"] == "retail_rules"
    preview = await chat(user["email"], "prepare")
    assert preview["planning_source"] == "continuation" and preview["primary_agent"] == "returns"
    assert preview["retail_operation"]["action_status"] == "pending_confirmation"
    assert store.business_snapshot() == seed
    confirmation = "Yes, please proceed."
    receipt = await chat(confirmation, "confirm")
    assert receipt["retail_operation"]["action_status"] == "executed"
    assert "Return requested" in receipt["response"]
    assert model.messages.create.await_count == 3
    assert await chat(confirmation, "confirm") == receipt
    tech = await chat("另外，网页登录提示 401", "tech")
    assert tech["primary_agent"] == "technical" and tech["retail_operation"] is None
    assert model.messages.create.await_count == 5
    assert store.business_snapshot()["orders"][order["order_id"]]["status"] == "return requested"


def test_retail_identity_and_confirmation_boundaries(tmp_path):
    path = os.getenv("TAU_RETAIL_TEST_SEED")
    if not path:
        pytest.skip("提供 TAU_RETAIL_TEST_SEED 可运行官方数据集接口契约")
    store = RetailStore(tmp_path / "retail.db", path, language="en")
    before = store.business_snapshot()
    order = next(o for o in before["orders"].values() if o["status"] == "pending")
    user_id = order["user_id"]
    runtime = RetailRuntime(store, None, "unused")
    args = dict(order_id=order["order_id"], reason="no longer needed")
    name = "cancel_pending_order"
    def call(tool, params, text="", account=user_id):
        return runtime.dispatch(tool, params, "http-owner", "conv", text, account)
    turn = store.begin_turn("http-owner", "conv")
    email = {"email": before["users"][user_id]["email"]}
    assert not call(name, args)["success"]
    assert not call("find_user_id_by_email", email, account="another-account")["success"]
    assert call("find_user_id_by_email", email)["success"]
    index = call("get_user_details", {"user_id": user_id})["owned_orders"]
    assert {row["order_id"] for row in index} == set(before["users"][user_id]["orders"])
    assert not call(name, {"order_id": args["order_id"]})["success"]
    other = next(o for o in before["orders"].values() if o["user_id"] != user_id)
    assert not call("get_order_details", {"order_id": other["order_id"]})["success"]
    preview = call(name, args)
    store.mark_pending_displayed("http-owner", "conv", preview["op_id"], turn, True)
    store.begin_turn("http-owner", "conv")
    assert not call(name, args, "No, please do not cancel.")["success"]
    assert store.business_snapshot() == before


@pytest.mark.asyncio
async def test_deferred_tool_still_has_execution_budget(services):
    _, _, model, _ = services
    store = SimpleNamespace(begin_turn=lambda *args: 1, conversation_log=lambda *args: [],
                            active_pending=lambda *args: [], save_turn_messages=lambda *args: None)
    runtime = RetailRuntime(store, model, "test")
    def block(i, expr):
        return ToolUseBlock(id=str(i), type="tool_use", name="calculate", input={"expression": expr})
    model.messages.create.side_effect = [
        SimpleNamespace(content=[block(1, "1+1"), block(2, "3+3")]),
        SimpleNamespace(content=[block(3, "2+2"), block(4, "3+3")]),
        SimpleNamespace(content=[block(5, "3+3")]),
        SimpleNamespace(content=[TextBlock(type="text", text="Done.")])]
    runtime.dispatch = lambda *args: {"success": True}
    _, traces = await runtime.handle_turn("Calculate", "user", "conv")
    assert [trace["result"]["success"] for trace in traces] == [True, False, True, False, True]



@pytest.mark.parametrize("message", [
    "请修改订单的收货地址，然后换成大一号",
    "Please cancel my pending orders and return the delivered items.",
    "Please change the payment method on my order.",
])
def test_transaction_remains_one_retail_task(message):
    decision = TaskPlanner.retail_plan(message, {})
    assert len(decision.plan.tasks) == 1
    assert decision.plan.tasks[0].agent == AgentType.RETURNS
    assert decision.plan.tasks[0].question == message


@pytest.mark.parametrize("message", [
    "订单重复扣款，请登记申诉工单",
    "退货页面登录报错 401",
    "Please create a support ticket about this order.",
    "What is your exchange policy?",
    "网页登录失败",
])
def test_transaction_rules_defer_other_roles_and_mixed_requests(message):
    assert TaskPlanner.retail_plan(message, {"returns_waiting": "details"}) is None
