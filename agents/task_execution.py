"""执行经过校验的客服任务图，隔离子任务上下文和业务回执。"""
from observability import tracer
import asyncio
import json
import logging
from dataclasses import dataclass, field, replace

from agents.agent_orchestrator import AgentResponse, OrchestratorResult
from agents.task_planner import TaskGoal
from core.conversation_state import merge_state
from core.intent_recognizer import UrgencyLevel
from orders.returns import receipt as return_receipt
from tickets.service import receipt as ticket_receipt

logger = logging.getLogger(__name__)


@dataclass
class TaskOutcome:
    task: TaskGoal
    reply: AgentResponse
    facts: dict = field(default_factory=dict)
    ticket: dict | None = None

    order_return: dict | None = None
    retail_operation: dict | None = None
    returns_waiting: str | None = None
    expected_operation: str | None = None

    @property
    def status(self):
        return self.reply.status

    def public(self, decision):
        return {**self.task.model_dump(mode="json"),
                "status": self.status, "executed_agent": self.reply.agent_type.value
                if self.status not in {"blocked", "clarify"} else None,
                "error_code": self.reply.error_code, "facts": self.facts,
                "source_scores": decision.scores.get(self.task.task_id, {}),
                "embedding_source": decision.embedding_sources.get(self.task.task_id, "not_used")}


def _stop(task, status, reason, code):
    return TaskOutcome(task, AgentResponse(task.agent, reason, False, status=status, error_code=code))


async def _run_task(orch, root, previous, task, outcomes, decision, single):
    with tracer.span("agent", task.agent.value, task_id=task.task_id) as attrs:
        result = await _run_task_impl(orch, root, previous, task, outcomes, decision, single)
        attrs.update(outcome=result.status, success=result.status != "failed")
        return result


async def _run_task_impl(orch, root, previous, task, outcomes, decision, single):
    """独立建上下文，只把声明的前置结果交给子 Agent。缺失的事实不能由生成文本补齐。"""
    if task.task_id in decision.clarify:
        return _stop(task, "clarify", f"请补充希望如何处理这个问题：{task.question}", "needs_clarification")
    evidence = []
    for dep in task.depends_on:
        upstream = outcomes[dep.task_id]
        if upstream.status != "success":
            return _stop(task, "blocked", f"前置问题「{upstream.task.question}」尚未完成，本项暂未执行。", "dependency_incomplete")
        missing = [key for key in dep.required_facts if key not in upstream.facts]
        if missing:
            return _stop(task, "blocked", "缺少前置任务的核实信息（" + "、".join(missing) + "），本项暂未执行。", "missing_facts")
        evidence.append({"task_id": dep.task_id, "facts": upstream.facts, "answer": upstream.reply.content[:1500]})

    child = None
    rec = orch._intent_recognizer
    try:
        context = root.context
        if root.task_context:
            context = await root.task_context(root.message if single else task.question)
        context += f"\n[本轮用户原话，遵守其中的条件和限制]\n{root.message}\n[本项交付要求]\n{task.expected_output}"
        if evidence:
            context += "\n[前置任务结果，facts 为结构化证据，answer 为客服说明]\n" + json.dumps(evidence, ensure_ascii=False)
        intent_group = rec._intent_group(task.intent)
        entities = root.entities
        if not single:
            # 规划器可能改写提问。新实体必须能在原话中找到，否则只采用已有的同域会话状态。
            mentioned = rec._extract_entities(task.question)
            current = rec._extract_entities(root.message)
            local = {k: [v for v in values if v in current.get(k, [])] for k, values in mentioned.items()}
            entities = merge_state(previous, local, intent_group, task.question, root.request_id)["entities"]
        # 子任务各自持有工具尝试和工单；同一轮共享身份、幂等回调和副作用操作去重集合。
        child = replace(root, message=root.message if single else task.question, context=context, entities=entities,
                        intent=task.intent, intent_group=intent_group, intent_confidence=task.confidence,
                        task_id=task.task_id, conversation_state=None, task_context=None, tool_attempts=[],
                        ticket=None, prepared_ticket=None, order_return=None, user_text=root.message, policy_only=task.policy_only,
                        expected_operation=(previous or {}).get("returns_op_id") if single and not (previous or {}).get("returns_ambiguous") else None,
                        read_only=root.read_only or decision.source == "fallback")
        reply = await orch._execute(child, task.agent)
    except Exception:
        logger.exception("子任务 %s 执行失败", task.task_id)
        reply = AgentResponse(task.agent, "本项处理暂时失败。", False, status="failed", error_code="task_failed")

    ticket = (child.prepared_ticket or child.ticket) if child else None
    facts = {}
    if ticket:
        # 编号和状态取自 SQLite 回执。草稿不能向后续任务提供已提交工单号。
        for key in ("draft_id", "ticket_no", "status", "order_ref"):
            if ticket.get(key):
                facts["ticket_status" if key == "status" else key] = ticket[key]
        reply.content = ticket_receipt(ticket)
        if not reply.success:
            reply.status = "partial"
    order_return = child.order_return if child else None
    if order_return:
        reply.content = return_receipt(order_return)
        facts.update(order_ref=order_return["order_id"], return_id=order_return["draft_id"],
                     return_status=order_return["status"])
    codes = child.entities.get("error_code", []) if child else []
    if ticket and ticket.get("summary"):
        # 草稿摘要只能说明用户报告过该错误，不能证明已经查过日志。
        codes = list(dict.fromkeys(codes + rec._extract_entities(ticket["summary"])["error_code"]))
    if codes:
        facts["reported_error_code"] = codes
    operation = child.retail_operation if child else None
    if operation:
        facts["return_id"] = operation["op_id"]
        facts["return_status"] = operation["action_status"]
        if operation.get("order_id"):
            facts["order_ref"] = operation["order_id"]
    return TaskOutcome(task, reply, facts, ticket, order_return, operation,
                       child.returns_waiting if child else None, child.expected_operation if child else None)


async def execute_plan(orch, req, previous, decision):
    """按拓扑分批调度。失败只阻塞后继；外层超时或取消会一并取消本批子任务。"""
    tasks = decision.plan.tasks
    outcomes = {}
    pending = {task.task_id: task for task in tasks}
    while pending:
        ready = [t for t in pending.values() if all(d.task_id in outcomes for d in t.depends_on)]
        async with asyncio.TaskGroup() as group:
            running = {t.task_id: group.create_task(_run_task(
                orch, req, previous, t, outcomes, decision, len(tasks) == 1)) for t in ready}
        for tid, future in running.items():
            outcomes[tid] = future.result()
            del pending[tid]

    ordered = [outcomes[t.task_id] for t in tasks]
    # 归档优先使用实际准备的草稿，避免同轮查询其他工单覆盖这张回执。
    req.order_return = next((o.order_return for o in ordered if o.order_return), None)
    req.retail_operation = next((o.retail_operation for o in ordered if o.retail_operation), None)
    waiting = next((o for o in ordered if o.returns_waiting), None)
    if waiting and req.conversation_state is not None:
        req.conversation_state.update(returns_waiting=waiting.returns_waiting, returns_op_id=waiting.expected_operation,
            returns_ambiguous=any(o.ticket for o in ordered))
    receipts = [o.ticket for o in ordered if o.ticket]
    req.ticket = next((o.ticket for o in ordered if o.ticket and
                       {"prepare_ticket"}.intersection(o.reply.tools_used)),
                      receipts[0] if receipts else None)
    replies = [o.reply for o in ordered]
    statuses = [o.status for o in ordered]
    status = "success" if all(s == "success" for s in statuses) else "partial"
    if "failed" in statuses and all(s in {"failed", "blocked"} for s in statuses):
        status = "failed"
    if len(tasks) == 1:
        content = replies[0].content
    elif receipts or req.order_return or req.retail_operation or waiting or status != "success":
        # 汇总时保留真实确认命令，以及每个失败或待澄清子问题的原因。
        content = "\n\n".join(f"{o.task.question}\n{o.reply.content}" for o in ordered)
    else:
        labeled = [replace(o.reply, content=f"子问题：{o.task.question}\n{o.reply.content}") for o in ordered]
        composed = await orch._composer.compose_result(req, labeled)
        content, status = composed.content, composed.status

    roles = list(dict.fromkeys(t.agent for t in tasks))
    head = ordered[0]
    reasons = ", ".join(f"{o.task.task_id}={o.task.agent.value}/{o.status}" for o in ordered)
    return OrchestratorResult(
        request_id=req.request_id, response=content, agent_type=head.reply.agent_type, intent=req.intent,
        primary_agent=roles[0], supporting_agents=roles[1:],
        agent_types=list(dict.fromkeys(o.reply.agent_type for o in ordered if o.status not in {"blocked", "clarify"})),
        escalated=any(r.escalate for r in replies) or req.urgency == UrgencyLevel.CRITICAL,
        tools_used=list(dict.fromkeys(name for r in replies for name in r.tools_used)),
        tool_traces=[dict(trace, task_id=o.task.task_id) for o in ordered for trace in o.reply.tool_traces],
        planning_source=decision.source, task_results=[o.public(decision) for o in ordered],
        routing_reason=f"{decision.source}: {reasons}", routing_confidence=req.intent_confidence,
        source_scores=decision.scores.get(head.task.task_id, {}),
        embedding_source=decision.embedding_sources.get(head.task.task_id, "not_used"),
        status=status, retryable=status == "failed" and not receipts and not req.order_return and not req.unsafe_tool_calls,
        error_code=next((r.error_code for r in replies if r.error_code), None),
    )
