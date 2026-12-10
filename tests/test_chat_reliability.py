"""HTTP 链路回归：使用 Redis 协议模拟器验证锁、事务、记忆和幂等行为。"""
import asyncio
import json
import sys
import types
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fakeredis.aioredis
import httpx
import pytest
import pytest_asyncio
from prometheus_client import CollectorRegistry

try:
    import chromadb
except ModuleNotFoundError:
    sys.modules["chromadb"] = types.ModuleType("chromadb")

import api.main as api
from agents.agent_orchestrator import (
    AgentOrchestrator, AgentType, BillingAgent, GeneralAgent, TechnicalAgent,
    ResponseComposer,
)
from agents.task_planner import PlanningDecision, TaskPlan, single_task
from agents.tools import AgentToolSpec
from evaluation.evaluator import EndToEndEvaluator, QualityScores
from core.concurrency import KeyedLocks
from core.intent_recognizer import IntentCategory, IntentRecognizer, IntentResult, UrgencyLevel
from memory.conversation_memory import MemoryManager
from monitor.performance_monitor import PerformanceMonitor


def text_response(text="回复完成", stop="end_turn"):
    return SimpleNamespace(content=[{"type": "text", "text": text}], stop_reason=stop)


@pytest_asyncio.fixture
async def services(monkeypatch):
    monkeypatch.setenv("ECHOMIND_ENV", "development")
    monkeypatch.delenv("ECHOMIND_API_TOKENS", raising=False)
    memory = MemoryManager.__new__(MemoryManager)
    memory._redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    memory._request_locks = KeyedLocks()
    memory._query_episodic = AsyncMock(return_value={})
    memory._get_profile = AsyncMock(return_value={})
    client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=text_response())))
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch._pool = {
        kind: [cls(client, "test-model")]
        for kind, cls in [(AgentType.GENERAL, GeneralAgent), (AgentType.BILLING, BillingAgent),
                          (AgentType.TECHNICAL, TechnicalAgent)]
    }
    orch._composer = ResponseComposer(client, "test-model")
    orch._recent_tool_traces = deque(maxlen=200)
    recognizer = IntentRecognizer.__new__(IntentRecognizer)

    async def plan(message, history=None):
        task = single_task(message, IntentCategory.REFUND, .95)
        return PlanningDecision(TaskPlan(tasks=[task]))

    orch._intent_recognizer = recognizer
    orch._planner = SimpleNamespace(plan=AsyncMock(side_effect=plan))
    monkeypatch.setattr(api, "_memory", memory)
    monkeypatch.setattr(api, "_orchestrator", orch)
    monkeypatch.setattr(api, "_monitor", None)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api.app), base_url="http://test") as http:
        yield memory, orch, client, http
    await memory._redis.aclose()


def body(message="退款规则", request_id="one", conv_id="c"):
    return {"message": message, "user_id": "u", "conv_id": conv_id, "client_request_id": request_id}


@pytest.mark.asyncio
async def test_return_chat_creates_draft_then_confirms_with_same_receipt(services, monkeypatch, tmp_path):
    from agents.agent_orchestrator import ReturnsAgent
    from agents.retail_tools import retail_tools
    from agents.task_planner import TaskPlanner
    from tickets.service import TicketService

    _, orch, model, http = services
    service = TicketService(tmp_path / "retail.db", seed_orders=True)
    monkeypatch.setattr(api, "_tickets", service)
    orch._pool[AgentType.RETURNS] = [ReturnsAgent(model, "test-model")]
    orch.set_shared_tools(retail_tools(service))
    orch._intent_recognizer.client, orch._intent_recognizer.model = model, "test"
    orch._planner = TaskPlanner(orch._intent_recognizer)
    question = "订单 SF1001 的蓝色 T 恤退一件，退回原支付方式 card-u1001"
    model.messages.create.side_effect = [
        SimpleNamespace(content=[{"type": "tool_use", "name": "submit_task_plan", "input": {"tasks": [{
            "task_id": "t1", "question": question, "intent": "return_request", "agent": "returns",
            "confidence": 0.98, "expected_output": "准备退货草稿",
        }]}}]),
        SimpleNamespace(content=[{"type": "tool_use", "id": "r", "name": "prepare_return", "input": {
            "order_id": "SF1001", "items": [{"item_id": "BLUE", "quantity": 1}], "refund_method": "card-u1001",
        }}]),
        text_response("草稿已准备。"),
    ]
    async def chat(message, request_id):
        response = await http.post("/chat", json={**body(message, request_id), "user_id": "u1001", "domain": "support"})
        assert response.status_code == 200
        return response.json()

    assert (await chat("核验身份 u1001@example.test", "verify"))["status"] == "success"
    prepared = await chat(question, "draft")
    assert prepared["ticket"] is None
    draft = prepared["order_return"]
    assert draft["status"] == "draft" and draft["items"][0]["item_id"] == "BLUE"
    assert service.check_return("u1001", "SF1001", "BLUE", 2)["eligible"]
    command = "确认退货 " + draft["draft_id"]
    first = await chat(command, "confirm")
    assert first["agent_type"] == "returns" and first["order_return"]["status"] == "return requested"
    assert (await chat(command, "retry"))["order_return"] == first["order_return"]
    assert service.check_return("u1001", "SF1001", "BLUE", 1)["remaining_quantity"] == 0


@pytest.mark.asyncio
async def test_billing_ticket_chat(services, monkeypatch, tmp_path):
    from agents.tools import billing_ticket_tools
    from tickets.service import TicketService
    _, orch, model, http = services
    service = TicketService(tmp_path / "tickets.db")
    monkeypatch.setattr(api, "_tickets", service)
    orch.set_shared_tools(billing_ticket_tools(service))
    model.messages.create.side_effect = [
        SimpleNamespace(content=[{"type": "tool_use", "id": "t", "name": "prepare_ticket",
                                  "input": {"order_ref": "A123", "summary": "用户反馈疑似重复扣款"}}]),
        text_response(),
    ]
    draft = (await http.post("/chat", json=body("帮我登记重复扣款"))).json()["ticket"]
    confirm = "确认提交 " + draft["draft_id"]
    first = (await http.post("/chat", json=body(confirm, "two"))).json()
    assert first["ticket"]["status"] == "pending_review"
    assert first == (await http.post("/chat", json=body(confirm, "two"))).json()
    assert first["ticket"] == (await http.post("/chat", json=body(confirm, "three"))).json()["ticket"]
    query = "查询工单 " + first["ticket"]["ticket_no"]
    assert first["ticket"] == (await http.post("/chat", json=body(query, "four", "new"))).json()["ticket"]
    assert model.messages.create.await_count == 2


@pytest.mark.asyncio
async def test_chat_reports_stage_timings_and_provider_usage_without_changing_replay(services):
    memory, orch, client, http = services
    client.messages.create.return_value = SimpleNamespace(content=[{"type":"text", "text":"回复完成"}],
        stop_reason="end_turn", usage=SimpleNamespace(input_tokens=15, output_tokens=8))
    first = await http.post("/chat", json=body())
    perf = first.json()["performance"]
    assert {"memory_read", "planning", "agent_execution"} <= set(perf["stages_ms"])
    assert perf["llm"]["calls"] == 1 and perf["llm"]["output_tokens"] == 8
    assert first.json() == (await http.post("/chat", json=body())).json()


@pytest.mark.asyncio
async def test_failed_turn_can_retry_after_recovery_without_duplicate_history(services):
    memory, orch, model, http = services
    model.messages.create.side_effect = RuntimeError("provider down")
    first = await http.post("/chat", json=body())
    assert first.status_code == 503
    assert first.json()["status"] == "failed" and first.json()["retryable"]
    assert await memory._redis.llen(memory._wm_key("u", "c")) == 0
    assert not await memory._redis.exists(memory._state_key("u", "c"))
    assert (await http.post("/chat", json=body("另一条消息"))).status_code == 409
    model.messages.create.side_effect = None
    recovered = await http.post("/chat", json=body())
    repeat = await http.post("/chat", json=body())
    assert recovered.status_code == repeat.status_code == 200
    assert recovered.json() == repeat.json()
    assert recovered.json()["status"] == "success"
    assert model.messages.create.await_count == 3  # 两次失败尝试 + 一次成功
    assert await memory._redis.llen(memory._wm_key("u", "c")) == 2
    assert await memory.get_trace(recovered.json()["request_id"])


@pytest.mark.asyncio
@pytest.mark.parametrize("text,stop,status,http_status", [
    ("", "end_turn", "failed", 503),
    ("退款需要先", "max_tokens", "partial", 200),
])
async def test_empty_and_truncated_answers_are_not_recorded_as_complete(services, text, stop, status, http_status):
    memory, orch, model, http = services
    model.messages.create.return_value = text_response(text, stop)
    response = await http.post("/chat", json=body())
    assert response.status_code == http_status and response.json()["status"] == status
    assert orch._pool[AgentType.BILLING][0].stats.success == 0
    if status == "partial":
        repeat = await http.post("/chat", json=body())
        assert repeat.json() == response.json()
        assert model.messages.create.await_count == 1


@pytest.mark.asyncio
async def test_unsafe_tool_is_recorded_before_execution_and_not_replayed(services):
    memory, orch, model, http = services
    writes = []

    async def write(req, args):
        marker = await memory.get_turn_receipt("u", "c", "one")
        assert marker["response"]["error_code"] == "tool_outcome_unknown"
        assert not marker["response"]["retryable"]
        writes.append(args)
        return {"success": True}

    orch.set_shared_tools({"write": AgentToolSpec("write", "test", {"type": "object"}, write, retry_safe=False)})
    model.messages.create.side_effect = [
        SimpleNamespace(content=[{"type": "tool_use", "id": "w", "name": "write", "input": {}}]),
        RuntimeError("lost model response"), RuntimeError("fallback down"),
    ]
    first = await http.post("/chat", json=body("请登记退款"))
    assert first.status_code == 503 and not first.json()["retryable"]
    model.messages.create.side_effect = None
    repeat = await http.post("/chat", json=body("请登记退款"))
    assert repeat.json() == first.json()
    assert len(writes) == 1 and model.messages.create.await_count == 2


@pytest.mark.asyncio
async def test_repeated_write_within_one_model_tool_loop_executes_once(services):
    memory, orch, model, http = services
    write = AsyncMock(return_value={"success": True})
    orch.set_shared_tools({"write": AgentToolSpec("write", "test", {"type": "object"}, write, retry_safe=False)})
    model.messages.create.side_effect = [
        SimpleNamespace(content=[{"type": "tool_use", "id": "w1", "name": "write", "input": {}}]),
        SimpleNamespace(content=[{"type": "tool_use", "id": "w2", "name": "write", "input": {}}]),
        text_response("已处理"),
    ]
    response = await http.post("/chat", json=body("请登记退款"))
    assert response.status_code == 200 and write.await_count == 1
    trace = await memory.get_trace(response.json()["request_id"])
    assert trace["tool_calls"][1]["success"] is False


@pytest.mark.asyncio
async def test_unsafe_tool_timeout_preserves_non_replayable_receipt(services, monkeypatch):
    memory, orch, model, http = services
    calls = 0

    async def generate(**kwargs):
        nonlocal calls
        calls += 1
        if calls == 1:
            return SimpleNamespace(content=[{"type": "tool_use", "id": "w", "name": "write", "input": {}}])
        await asyncio.Event().wait()

    write = AsyncMock(return_value={"success": True})
    orch.set_shared_tools({"write": AgentToolSpec("write", "test", {"type": "object"}, write, retry_safe=False)})
    model.messages.create.side_effect = generate
    original_timeout = asyncio.timeout
    monkeypatch.setattr(api.asyncio, "timeout", lambda seconds: original_timeout(.2))
    first = await http.post("/chat", json=body("请登记退款"))
    assert first.status_code == 504
    repeat = await http.post("/chat", json=body("请登记退款"))
    assert repeat.status_code == 503 and not repeat.json()["retryable"]
    assert write.await_count == 1 and calls == 2
    assert await memory._redis.llen(memory._wm_key("u", "c")) == 0


@pytest.mark.asyncio
async def test_concurrent_retries_execute_once_and_bind_authenticated_identity(services, monkeypatch):
    memory, orch, model, http = services
    token = "test-token-with-at-least-24-characters"
    monkeypatch.setenv("ECHOMIND_API_TOKENS", json.dumps({token: {"user_id": "real", "role": "user"}}))
    headers = {"Authorization": "Bearer " + token}
    first, second = await asyncio.gather(*(http.post("/chat", json=body(), headers=headers) for _ in range(2)))
    assert first.status_code == second.status_code == 200
    assert first.json() == second.json() and model.messages.create.await_count == 1
    assert await memory._redis.llen(memory._wm_key("real", "c")) == 2
    assert not await memory._redis.exists(memory._wm_key("u", "c"))
    assert (await http.get("/monitor", headers=headers)).status_code == 403
    assert (await http.post("/chat", json=body())).status_code == 401


@pytest.mark.asyncio
async def test_slots_survive_turns_but_reset_for_another_order_or_conversation(services):
    memory, orch, model, http = services
    await http.post("/chat", json=body("订单号 #12345，昨天支付99元", "first"))
    second = await http.post("/chat", json=body("退款多久到？", "second"))
    assert second.json()["entities"]["order_id"] == ["12345"]
    assert second.json()["entities"]["amount"] == ["99元"]
    assert second.json()["entities"]["date"] == ["昨天"]
    third = await http.post("/chat", json=body("另一笔订单 #67890", "third"))
    assert third.json()["entities"]["order_id"] == ["67890"]
    assert not third.json()["entities"]["amount"] and not third.json()["entities"]["date"]
    other = await http.post("/chat", json=body("退款多久到？", "fourth", "other"))
    assert not other.json()["entities"]["order_id"]
    state = json.loads(await memory._redis.get(memory._state_key("u", "c")))
    assert state["sources"]["order_id"] == third.json()["request_id"]


@pytest.mark.asyncio
async def test_dialog_evaluation_uses_same_slot_merge_as_chat(services):
    memory, orch, model, http = services
    evaluator = EndToEndEvaluator.__new__(EndToEndEvaluator)
    evaluator._orchestrator = orch
    evaluator._judge = SimpleNamespace(judge=AsyncMock(return_value=QualityScores(1, 1, 1, 1)))
    results = await evaluator._evaluate_dialog_case({
        "turns": ["订单号 #12345，昨天支付99元", "退款多久到？"],
        "expected_entities": {"order_id": ["12345"], "amount": ["99元"]},
    }, 0)
    assert results[-1].passed and results[-1].metadata["deterministic_checks"]["entities"]
    assert results[-1].metadata["entities"]["date"] == ["昨天"]


@pytest.mark.asyncio
async def test_http_timing_includes_memory_commit_and_metrics_work_without_extra_port(services, monkeypatch):
    memory, orch, model, http = services
    registry = CollectorRegistry()
    monitor = PerformanceMonitor(orch, SimpleNamespace(), registry=registry)
    monkeypatch.setattr(api, "_monitor", monitor)
    original_commit = memory.commit_turn

    async def delayed_commit(*args, **kwargs):
        await asyncio.sleep(.025)
        return await original_commit(*args, **kwargs)

    monkeypatch.setattr(memory, "commit_turn", delayed_commit)
    response = await http.post("/chat", json=body())
    total = float(response.headers["Server-Timing"].split("=")[1])
    assert total >= response.json()["latency_ms"] + 20
    samples = [s for metric in registry.collect() for s in metric.samples]
    assert next(s.value for s in samples if s.name == "requests_total") == 1
    assert next(s.value for s in samples if s.name == "chat_latency_ms_count") == 1
    histogram = monitor._prom["agent_latency_ms"].labels(agent="bucket-check")
    histogram.observe(3000)
    assert next(s.value for s in histogram.collect()[0].samples
                if s.name.endswith("_bucket") and s.labels["le"] == "3000.0") == 1

@pytest.mark.asyncio
async def test_planned_chat_combines_sqlite_receipt_and_technical_answer(services, tmp_path):
    from agents.task_planner import TaskPlanner
    from agents.tools import billing_ticket_tools
    from tickets.service import TicketService

    memory, orch, client, http = services
    service = TicketService(tmp_path / "planned.db")
    orch.set_shared_tools(billing_ticket_tools(service))
    rec = orch._intent_recognizer
    rec.client, rec.model = client, "test"
    orch._planner = TaskPlanner(rec)
    message = "订单 A12345 重复扣款，请帮我登记。另外登录 401 怎么办？"
    tasks = [
        {"task_id": "t1", "intent": "payment_issue", "agent": "billing", "question": "登记订单 A12345 重复扣款",
         "confidence": .98, "expected_output": "说明登记结果"},
        {"task_id": "t2", "intent": "technical_login", "agent": "technical", "question": "登录 401 怎么办？",
         "confidence": .95, "expected_output": "提供排查步骤"},
    ]

    async def generate(**kwargs):
        visible = {t["name"] for t in kwargs.get("tools", [])}
        if "submit_task_plan" in visible:
            return SimpleNamespace(content=[{"type": "tool_use", "name": "submit_task_plan", "input": {"tasks": tasks}}])
        if "lookup_error_code" in visible:
            assert "prepare_ticket" not in visible
            return text_response("401 时先核对登录凭证。")
        assert "prepare_ticket" in visible
        if kwargs["messages"][-1]["content"] == tasks[0]["question"]:
            return SimpleNamespace(content=[{"type": "tool_use", "id": "w", "name": "prepare_ticket",
                                  "input": {"order_ref": "A12345", "summary": "用户报告重复扣款"}}])
        return text_response("草稿已准备。")

    client.messages.create.side_effect = generate
    payload = body(message, "compound")
    first = (await http.post("/chat", json=payload)).json()
    assert first["status"] == "success" and first["planning_source"] == "llm"
    assert first["ticket"]["draft_id"] == first["task_results"][0]["facts"]["draft_id"]
    assert "确认提交 " + first["ticket"]["draft_id"] in first["response"] and "核对登录凭证" in first["response"]
    assert first["task_results"][1]["facts"]["reported_error_code"] == ["401"]
    assert memory._query_episodic.await_count == 4  # 每个子问题各查 active 和 expired 一次
    assert client.messages.create.await_count == 4  # 一次规划，账单两次，技术一次
    assert (await http.post("/chat", json=payload)).json() == first
    assert client.messages.create.await_count == 4
    assert await memory._redis.llen(memory.ARCHIVE_QUEUE) == 1
    trace = await memory.get_trace(first["request_id"])
    assert trace["tool_calls"][0]["task_id"] == "t1"


@pytest.mark.asyncio
async def test_fallback_task_rejects_even_idempotent_write(services, tmp_path):
    from agents.tools import billing_ticket_tools
    from tickets.service import TicketService

    _, orch, client, http = services
    decision = await orch._planner.plan("解释账单规则")
    decision.source = "fallback"
    orch._planner.plan = AsyncMock(return_value=decision)
    orch.set_shared_tools(billing_ticket_tools(TicketService(tmp_path / "readonly.db")))
    client.messages.create.side_effect = [
        SimpleNamespace(content=[{"type": "tool_use", "id": "w", "name": "prepare_ticket",
                                  "input": {"summary": "不应写入"}}]), text_response("账单规则说明"),
    ]
    response = (await http.post("/chat", json=body("解释账单规则"))).json()
    assert response["ticket"] is None and "prepare_ticket" not in response["tools_used"]
    assert "prepare_ticket" not in {t["name"] for t in client.messages.create.await_args_list[0].kwargs["tools"]}
    trace = orch.get_tool_trace(response["request_id"])
    assert trace["tool_calls"][0]["success"] is False

