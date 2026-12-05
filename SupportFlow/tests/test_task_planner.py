"""任务图、降级策略和执行边界的确定性回归测试。"""
import asyncio
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from pydantic import ValidationError

from agents.agent_orchestrator import AgentOrchestrator, AgentResponse, Request
from agents.task_planner import AgentType, PlanningDecision, TaskPlan, TaskPlanner
from core.intent_recognizer import IntentCategory, IntentRecognizer


def task(tid="t1", question="如何排查登录失败？", intent="technical_login", agent="technical", **kwargs):
    return dict(task_id=tid, question=question, intent=intent, agent=agent,
                expected_output="给出排查方向", **{"confidence": .9, **kwargs})


def planner(tasks):
    rec = IntentRecognizer.__new__(IntentRecognizer)
    rec.model = "test"
    rec._embedding_enabled = True
    rec._embedding_recognize = AsyncMock(return_value={"intent": IntentCategory.TECHNICAL_LOGIN,
                                                        "confidence": .9, "source": "test"})
    result = SimpleNamespace(content=[dict(type="tool_use", name="submit_task_plan", input={"tasks": tasks})])
    rec.client = SimpleNamespace(messages=SimpleNamespace(create=AsyncMock(return_value=result)))
    return TaskPlanner(rec)


@pytest.mark.parametrize("tasks", [
    [], [task(), task()], [task(action="prepare_ticket")], [task(agent="billing")],
    [task(depends_on=[{"task_id": "t2"}])], [task(depends_on=[{"task_id": "t1"}])],
    [task(depends_on=[{"task_id": "t2"}]), task("t2", depends_on=[{"task_id": "t1"}])],
    [task(confidence=True)], [task(confidence=1.1)], [task(question=" ")],
    [task("t" + str(i)) for i in range(1, 6)],
])
def test_invalid_plan_rejected(tasks):
    with pytest.raises(ValidationError):
        TaskPlan.model_validate({"tasks": tasks})


@pytest.mark.asyncio
async def test_simple_plan_one_model_call_no_embedding():
    p = planner([task()])
    result = await p.plan("无法登录", [{"role": "user", "content": "之前还能登录"}])
    assert result.source == "llm" and not result.clarify
    call = p.recognizer.client.messages.create.await_args.kwargs
    assert call["tool_choice"]["name"] == "submit_task_plan"
    assert "之前还能登录" in call["messages"][0]["content"]
    p.recognizer._embedding_recognize.assert_not_awaited()


@pytest.mark.asyncio
async def test_fallback_has_no_second_llm_call_and_unclear_compound_clarifies():
    p = planner([task(action="not_allowed")])
    simple = await p.plan("登录失败")
    assert simple.source == "fallback" and not simple.clarify
    p.recognizer.client.messages.create.side_effect = TimeoutError
    compound = await p.plan("登录失败，同时请登记退款")
    assert compound.clarify == {"t1"}
    assert p.recognizer.client.messages.create.await_count == 2


@pytest.mark.asyncio
async def test_only_low_confidence_tasks_use_signals_and_conflicts_clarify():
    p = planner([task(), task("t2", question="想问一下", intent="refund", agent="billing", confidence=.2)])
    result = await p.plan("无法登录，同时想问退款")
    assert result.clarify == {"t2"}
    p.recognizer._embedding_recognize.assert_awaited_once_with("想问一下")
    assert result.embedding_sources == {"t2": "test"}


def orchestrator(tasks, execute):
    orch = AgentOrchestrator.__new__(AgentOrchestrator)
    orch._planner = planner(tasks)
    orch._intent_recognizer = orch._planner.recognizer
    orch._recent_tool_traces = deque(maxlen=10)
    orch._composer = SimpleNamespace(compose_result=AsyncMock(return_value=SimpleNamespace(content="汇总", status="success")))
    orch._execute = execute
    return orch


@pytest.mark.asyncio
async def test_parallel_contexts_are_isolated_and_fact_dependency_waits():
    tasks = [task("t3", "解释这个错误码", depends_on=[{"task_id": "t1", "required_facts": ["reported_error_code"]}]),
             task("t1", "登录 401"), task("t2", "退款规则", "refund", "billing")]
    seen = {}
    released = asyncio.Event()
    async def execute(req, role):
        seen[req.task_id] = req
        if req.task_id in {"t1", "t2"}:
            if {"t1", "t2"} <= seen.keys():
                released.set()
            await asyncio.wait_for(released.wait(), 1)
        else:
            assert released.is_set() and '"reported_error_code": ["401"]' in req.context
        return AgentResponse(role, req.task_id, True)
    orch = orchestrator(tasks, execute)
    async def retrieve(query):
        return f"专属资料({query})"
    req = Request("登录 401，同时了解退款规则", "u", "c", task_context=AsyncMock(side_effect=retrieve))
    result = await orch.run(req)
    assert result.status == "success" and result.response == "汇总"
    assert [t["task_id"] for t in result.task_results] == ["t3", "t1", "t2"]
    assert "专属资料(退款规则)" in seen["t2"].context and "专属资料(登录 401)" not in seen["t2"].context
    assert seen["t1"].tool_attempts is not seen["t2"].tool_attempts
    assert not seen["t2"].entities["error_code"]
    assert req.task_context.await_count == 3
    orch._composer.compose_result.assert_awaited_once()


@pytest.mark.asyncio
async def test_missing_fact_blocks_descendant_but_independent_task_completes():
    tasks = [task(), task("t2", depends_on=[{"task_id": "t1", "required_facts": ["ticket_no"]}]),
             task("t3", depends_on=[{"task_id": "t2"}]), task("t4")]
    execute = AsyncMock(side_effect=lambda req, role: AgentResponse(role, "模型声称工单 T-123 已提交", True))
    orch = orchestrator(tasks, execute)
    result = await orch.run(Request("请说明处理情况", "u", "c"))
    assert execute.await_count == 2 and result.status == "partial"
    assert [r["status"] for r in result.task_results] == ["success", "blocked", "blocked", "success"]
    assert result.task_results[1]["error_code"] == "missing_facts"
    orch._composer.compose_result.assert_not_awaited()

@pytest.mark.asyncio
async def test_residence_statement_preserves_general_reply_without_business_receipt():
    message = "我现在更改住址了，我住在北京"
    tasks = [task(question=message, intent="request", agent="general")]
    execute = AsyncMock(return_value=AgentResponse(AgentType.GENERAL, "了解，你现在住在北京。", True))
    result = await orchestrator(tasks, execute).run(Request(message, "u", "c"))
    assert result.status == "success" and not result.error_code
    assert result.response == "了解，你现在住在北京。"
    assert not result.task_results[0]["facts"]
