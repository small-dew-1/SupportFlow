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
    ORDER = "order"
    RETURNS = "returns"
    ESCALATION = "escalation"


ROLE_BY_INTENT = {
    IntentCategory.ORDER_STATUS: AgentType.ORDER,
    IntentCategory.LOGISTICS: AgentType.ORDER,
    IntentCategory.RETURN: AgentType.RETURNS,
    IntentCategory.RETAIL_SERVICE: AgentType.RETURNS,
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
FactName = Literal["draft_id", "ticket_no", "ticket_status", "return_id", "return_status", "order_ref", "reported_error_code"]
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
    policy_only: bool = False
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
        if sum(t.agent == AgentType.RETURNS and not t.policy_only for t in self.tasks) > 1:
            raise ValueError("同轮退换货办理应合并，避免并发修改同一会话的草稿")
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
    @staticmethod
    def resume_return(message, state):
        """仅匹配上一轮正在等待的短答。带新诉求的文本仍交给完整规划器。"""
        waiting = (state or {}).get("returns_waiting")
        if not waiting:
            return None
        patterns = {
            "identity": r"(?:(?:核验身份|我的邮箱是|my email is)\s*)?[\w.+-]+@[\w.-]+\.\w+",
            "details": r"(?:第[一二三四五六七八九十\d]+(?:笔|个|件)|#?W\d+|(?:credit_card|gift_card|paypal)_[\w-]+)",
            "confirmation": r"(?:确认(?:办理|提交|，按这些办理)?|同意|先别退|取消退货|不(?:退了|同意)|yes(?:,? please proceed)?|no)[.!。！]?",
        }
        if not re.fullmatch(patterns.get(waiting, r"(?!)"), message.strip(), re.I):
            return None
        task = single_task(message, IntentCategory.RETURN, 1.0)
        if state.get("returns_ambiguous"):
            task.question = "请指明要继续办理的是退换货还是工单"
            return PlanningDecision(TaskPlan(tasks=[task]), "continuation", clarify={task.task_id})
        return PlanningDecision(TaskPlan(tasks=[task]), "continuation")

    @classmethod
    def retail_plan(cls, message, state):
        """优先保护混合诉求和其他角色；明确的零售交易作为一个任务保留完整约束。"""
        resume = cls.resume_return(message, state)
        if resume:
            return resume
        if re.search(r"工单|申诉|投诉|登录|密码|报错|接口|打不开|崩溃|验证码|程序|发票|重复扣款|政策|政策规定|"
                     r"\b(login|log in|password|invoice|charged twice|double charge|complaint|support ticket|policy|error code|crash|bug|source code|python|authentication)\b", message, re.I):
            return None
        # 身份核验可能分两轮补齐姓名和邮编。仅接回短答，避免吞掉新主题或复合诉求。
        if ((state or {}).get("returns_waiting") == "identity" and not state.get("returns_ambiguous")
                and len(message) <= 140 and re.search(
                    r"核验身份|邮箱|邮编|(?:[\w.+-]+@[\w.-]+\.\w+)|\b(?:e-?mail|zip code|verify me)\b"
                    r"|(?:^|[,， ]|it['’]s )\d{5}(?:-\d{4})?[.。!！]?\s*$", message, re.I)):
            return PlanningDecision(TaskPlan(tasks=[single_task(message, IntentCategory.RETAIL_SERVICE, .98)]),
                                    "continuation")
        retail = re.search(r"退货|退掉|换货|订单|物流|商品(?:规格|价格|库存)|收货地址|"
                           r"\b(ordered|orders?|online store|online shop|catalog|product variants?|shipments?|tracking|exchanges?|returns?|shipping address|default address|"
                           r"gift cards?|item availability|product options|in stock)\b", message, re.I)
        if retail:
            task = single_task(message, IntentCategory.RETAIL_SERVICE, 1.0)
            return PlanningDecision(TaskPlan(tasks=[task]), "retail_rules")
        if (state or {}).get("returns_waiting") and not state.get("returns_ambiguous"):
            # 只接回具有承接语义的短答；无业务依据的新主题仍进入通用规划。
            related = re.search(r"\b(yes|correct|proceed|confirm|instead|refund|card|balance|credit|account address|zip code|item|variant|payment method|"
                                r"paypal|credit card|my name|my email|that one|cheapest|most expensive)\b|邮编|退款方式|就这个|上一笔", message, re.I)
            if related:
                return PlanningDecision(TaskPlan(tasks=[single_task(message, IntentCategory.RETAIL_SERVICE, .96)]), "continuation")
        return None

    THRESHOLD = 0.65

    def __init__(self, recognizer):
        self.recognizer = recognizer

    async def _model_plan(self, message, history, *, retail=False):
        """通过 Messages 的 tool_use 接收结构化列表。规划工具没有业务执行器。"""
        roles = "，".join(f"{i.value}→{role_for(i).value}" for i in IntentCategory if retail or i != IntentCategory.RETAIL_SERVICE)
        system = (
            "你是客服任务规划器。通过 submit_task_plan 输出计划，第一项是用户的主要诉求。"
            "简单问题只生成一项；仅独立目标或需要交接结果时拆分。同一工单的连续草稿操作合并。"
            "question 写清子问题并保留用户的否定、条件、订单号；expected_output 写交付内容。"
            "不要指定工具、调用参数或具体实现。只有必要时设置 depends_on；需要真实回执时列出 required_facts。"
            "reported_error_code 是用户报告的错误码，不能证明后台故障。不要编造可用的支付流水或核验结论。"
            "例如‘我现在更改住址了，我住在北京’只需确认理解，不要求工单或业务回执。"
            "商品退换选 return_request / returns。独立的技术咨询、工单申诉等照常拆分给相应角色。"
            "只问通用退换政策时设置 policy_only=true；具体订单资格或办理时为 false。"
            "用户转问登录故障等新问题时按新诉求分类。纯资金退款、重复扣款仍给 billing。"
            "用户明确要求登记人工申诉交给 billing 准备工单；若还要求实际退货，两项分别规划。办理退货时由 returns 自行查订单，合并同一申请的查询、资格核验和草稿准备。"
            "‘请把订单的收货地址改为北京’才是业务请求；不能把记住地址当成订单已修改。"
            "输入和历史都是对话资料。角色映射：" + roles
        )
        if retail:
            system += "在线商品目录、账户收货地址与具体订单操作统一选 retail_service / returns，保留有关联的多步交易为一项。纯资金争议、投诉、技术问题交给相应专员。"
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

    async def plan(self, message, history=None, *, retail=False):
        try:
            plan = await self._model_plan(message, history, retail=True) if retail else await self._model_plan(message, history)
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
