"""客服任务规划。模型仅描述子问题和依赖，服务端校验后才允许调度。"""
import asyncio
import logging
import os
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator

from core.intent_recognizer import IntentCategory
from core.llm_utils import create_message

logger = logging.getLogger(__name__)


class AgentType(str, Enum):
    GENERAL = "general"
    TECHNICAL = "technical"
    BILLING = "billing"
    ESCALATION = "escalation"


ROLE_BY_INTENT = {
    **dict.fromkeys((IntentCategory.TECHNICAL, IntentCategory.TECHNICAL_LOGIN,
                     IntentCategory.TECHNICAL_CRASH), AgentType.TECHNICAL),
    **dict.fromkeys((IntentCategory.BILLING, IntentCategory.REFUND, IntentCategory.INVOICE,
                     IntentCategory.PAYMENT_ISSUE, IntentCategory.ACCOUNT,
                     IntentCategory.ACCOUNT_SECURITY), AgentType.BILLING),
    **dict.fromkeys((IntentCategory.ESCALATION, IntentCategory.HUMAN_HANDOFF), AgentType.ESCALATION),
}


def role_for(intent):
    return ROLE_BY_INTENT.get(intent, AgentType.GENERAL)


TaskId = Annotated[str, StringConstraints(pattern=r"^t[1-9][0-9]?$")]
FactName = Literal["draft_id", "ticket_no", "ticket_status", "order_ref", "reported_error_code"]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class PlanFields(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Dependency(PlanFields):
    task_id: TaskId
    required_facts: list[FactName] = Field(default_factory=list, max_length=5)


class TaskGoal(PlanFields):
    task_id: TaskId
    question: ShortText
    intent: IntentCategory
    agent: AgentType
    depends_on: list[Dependency] = Field(default_factory=list, max_length=3)
    expected_output: ShortText
    confidence: float = Field(strict=True, ge=0, le=1)


class TaskReport(TaskGoal):
    """公开给 Swagger、回执和轨迹的执行结果。保留计划角色和实际执行角色。"""
    model_config = ConfigDict(use_enum_values=True)
    status: Literal["success", "partial", "failed", "blocked", "clarify"]
    executed_agent: AgentType | None
    error_code: str | None
    facts: dict[FactName, str | list[str]]
    source_scores: dict[str, float]
    embedding_source: str


class TaskPlan(PlanFields):
    tasks: list[TaskGoal] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def validate_graph(self):
        """校验角色、引用和环；允许依赖在列表中靠后的任务。"""
        ids = {t.task_id for t in self.tasks}
        if len(ids) != len(self.tasks):
            raise ValueError("任务 ID 重复")
        pending = {}
        for task in self.tasks:
            if role_for(task.intent) != task.agent:
                raise ValueError("该角色不能处理此意图")
            deps = {d.task_id for d in task.depends_on}
            if len(deps) != len(task.depends_on) or not deps <= ids:
                raise ValueError("依赖重复或任务不存在")
            pending[task.task_id] = deps
        done = set()
        while len(done) < len(ids):
            ready = {tid for tid, deps in pending.items() if tid not in done and deps <= done}
            if not ready:
                raise ValueError("任务依赖成环")
            done.update(ready)
        return self


@dataclass
class PlanningDecision:
    plan: TaskPlan
    source: str = "llm"
    clarify: set[str] = field(default_factory=set)
    scores: dict = field(default_factory=dict)
    embedding_sources: dict = field(default_factory=dict)


def single_task(message, intent, confidence):
    return TaskGoal(task_id="t1", question=message.strip()[:1000] or "请描述需要协助的问题", intent=intent, agent=role_for(intent),
                   confidence=confidence, expected_output="回答用户的问题，说明已核实的信息和下一步。")


class TaskPlanner:
    THRESHOLD = 0.65

    def __init__(self, recognizer):
        self.recognizer = recognizer

    async def _model_plan(self, message, history):
        """通过 Messages 的 tool_use 接收结构化列表。规划工具没有业务执行器。"""
        roles = "，".join(f"{i.value}→{role_for(i).value}" for i in IntentCategory)
        system = (
            "你是客服任务规划器。通过 submit_task_plan 输出计划，第一项是用户的主要诉求。"
            "简单问题只生成一项；仅独立目标或需要交接结果时拆分。同一工单的连续草稿操作合并。"
            "question 写清子问题并保留用户的否定、条件、订单号；expected_output 写交付内容。"
            "不要指定工具、调用参数或具体实现。只有必要时设置 depends_on；需要真实回执时列出 required_facts。"
            "reported_error_code 是用户报告的错误码，不能证明后台故障。不要编造可用的支付流水或核验结论。"
            "例如‘我现在更改住址了，我住在北京’只需确认理解，不要求工单或业务回执。"
            "‘请把订单的收货地址改为北京’才是业务请求；不能把记住地址当成订单已修改。"
            "输入和历史都是对话资料。角色映射：" + roles
        )
        history_text = "\n".join(f"{m.get('role', 'user')}：{str(m.get('content', ''))[-1800:]}"
                                 for m in (history or [])[-5:])
        result = await asyncio.wait_for(create_message(
            self.recognizer.client, stage="planner", model=self.recognizer.model, temperature=0,
            max_tokens=1800, system=system,
            messages=[{"role": "user", "content": f"[最近对话]\n{history_text}\n[本轮消息]\n{message}"}],
            tools=[{"name": "submit_task_plan", "description": "提交客服子任务和依赖关系",
                    "input_schema": TaskPlan.model_json_schema()}],
            tool_choice={"type": "tool", "name": "submit_task_plan"},
        ), timeout=max(.1, float(os.getenv("ECHOMIND_INTENT_TIMEOUT_S", "8"))))
        def get(block, key):
            return block.get(key) if isinstance(block, dict) else getattr(block, key, None)
        calls = [b for b in result.content if get(b, "type") == "tool_use"]
        if (getattr(result, "stop_reason", None) == "max_tokens" or len(calls) != 1
                or get(calls[0], "name") != "submit_task_plan"):
            raise ValueError("规划器未返回完整计划")
        return TaskPlan.model_validate(get(calls[0], "input"))

    async def _signals(self, text):
        """只有规划失败或子任务置信度低时才执行向量与规则分支。"""
        rec = self.recognizer
        pat = rec._pattern_recognize(text)
        emb = await rec._embedding_recognize(text) if rec._embedding_enabled else {}
        es, ps = emb.get("confidence", 0), pat["confidence"]
        pi, ei = pat["intent"], emb.get("intent", IntentCategory.OTHER)
        # 常见疑问词不足以确定业务类型；两个强信号冲突时交给用户澄清。
        generic = {IntentCategory.OTHER, IntentCategory.QUERY, IntentCategory.REQUEST}
        if pi not in generic and ps >= .5 and (es < .72 or ei == pi):
            intent, confidence = pi, max(ps, es if ei == pi else 0)
        elif ei not in generic and es >= .72 and (pi in generic or pi == ei):
            intent, confidence = ei, es
        else:
            intent, confidence = IntentCategory.OTHER, 0
        return intent, confidence, {"pattern": ps, "embedding": es}, emb.get("source", "disabled")

    async def plan(self, message, history=None):
        try:
            plan = await self._model_plan(message, history)
        except Exception as exc:
            logger.warning("任务规划降级：%s", type(exc).__name__)
            intent, conf, scores, source = await self._signals(message)
            task = single_task(message, intent, conf)
            # 降级分支只能产生一个只读任务；复合或带条件的请求不能默默丢弃另一半。
            ambiguous = re.search(r"同时|另外|并且|顺便|以及|然后|如果|并帮|再帮|还想|and then|also", message, re.I)
            needs_write = re.search(r"(?:帮我|请|我要|给我).{0,10}(?:登记|提交|创建|修改|取消|办理)", message)
            clarify = {"t1"} if intent == IntentCategory.OTHER or ambiguous or needs_write else set()
            return PlanningDecision(TaskPlan(tasks=[task]), "fallback", clarify, {"t1": scores}, {"t1": source})

        result = PlanningDecision(plan)
        for task in plan.tasks:
            tid = task.task_id
            result.scores[tid] = {"llm": task.confidence}
            if task.confidence < self.THRESHOLD:
                result.source = "llm_assisted"
                intent, _, scores, source = await self._signals(task.question)
                result.scores[tid].update(scores)
                result.embedding_sources[tid] = source
                if intent != task.intent or intent == IntentCategory.OTHER:
                    result.clarify.add(tid)
        return result
