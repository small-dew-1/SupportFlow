"""SupportFlow 零售执行入口。可见身份、交易授权与工具回执都来自当前 SQLite 会话。"""
import json
import re
import uuid
from contextlib import closing
from pathlib import Path

from jsonschema import validate, ValidationError
from core.llm_utils import create_message, extract_text_content
from retail.retail_domain import WRITE_KINDS
from retail.retail_store import evaluate_confirmation, safe_calculate

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = json.loads((ROOT / "retail/tool_schemas.json").read_text(encoding="utf8"))
POLICY = (ROOT / "knowledge/retail/policy.md").read_text(encoding="utf8")
INSTRUCTIONS = """Answer in the customer's language. Verify identity using details actually supplied by this customer.
Resolve indirect order references by reading their orders. Look up variants and prices when the user gives preferences.
Track all requested items and constraints, handle read-only work before preparing writes, and continue outstanding work after success.
Each write tool prepares an exact preview. Once the user confirms in a later turn call it again with identical arguments.
For changes to the plan prepare a new preview. Never request internal operation IDs from the customer. Use one tool at a time.
Do not claim an order changed until the tool records execution. Only transfer when the policy calls for it.
Keep a checklist of all customer requests across orders. Before preparing a change, check whether its resulting
status would block another requested change. For a pending order, make address and payment changes before modifying
items. For incompatible actions on a delivered order, explain the conflict and ask which action to prioritize.
For item comparisons verify every requested option, availability and the price across matching variants.
For indirect references to an old shipping address, original payment, or product, retrieve the actual source
order. Copy exact recorded fields. Do not infer missing postal/address details or silently substitute defaults.
Use the verified account order index to enumerate all matching orders, then verify the target order's current state.
Treat mandatory item options and price limits as hard constraints; report no match when they cannot all be met.
Keep unchanged options when requested. For multiple items record the chosen variants and payment separately by order.
After each receipt check which requests are still outstanding. Report the actual recorded status for each order."""


class RetailTurnExhausted(RuntimeError):
    """模型停止产出有效回复时，保留工具轨迹供评测核对副作用。"""

    def __init__(self, traces):
        super().__init__("Retail turn exhausted its tool budget or returned an empty reply")
        self.traces = traces


class RetailRuntime:
    def __init__(self, store, client, model, *, allowed_writes=None):
        self.store, self.client, self.model = store, client, model
        self.schemas = {s["name"]: s for s in SCHEMAS if allowed_writes is None
                        or s["name"] not in WRITE_KINDS or s["name"] in allowed_writes}

    def dispatch(self, name, args, owner, conv, text, account=None, *, allow_execute=True):
        store = self.store
        if name not in self.schemas:
            return {"success": False, "error": "Unknown tool"}
        try:
            validate(args, self.schemas[name]["input_schema"])
        except ValidationError as exc:
            return {"success": False, "error": exc.message}
        if name.startswith("find_user_id_by_"):
            # 线上 Bearer 已绑定业务账号时，核验不可切换到其他零售用户。
            if account:
                with closing(store._connect()) as db:
                    if name.endswith("email"):
                        found = db.execute("SELECT user_id FROM users WHERE email_lower=?", (args["email"].lower().strip(),)).fetchall()
                    else:
                        found = db.execute("SELECT user_id FROM users WHERE first_lower=? AND last_lower=? AND zip=?",
                            (args["first_name"].lower().strip(), args["last_name"].lower().strip(), args["zip"].strip())).fetchall()
                    if len(found) != 1 or found[0][0] != account:
                        return {"success": False, "error": "Identity does not match the signed-in account"}
            if name.endswith("email"):
                return store.find_user_by_email(owner, conv, args["email"])
            return store.find_user_by_name_zip(owner, conv, args["first_name"], args["last_name"], args["zip"])
        bound = store.bound_user_id(owner, conv)
        if not bound or account and bound != account:
            if name != "transfer_to_human_agents":
                return {"success": False, "error": "Verify the current customer first"}
        if name in WRITE_KINDS:
            return store.write_action(owner, conv, name, args, text, allow_execute=allow_execute)
        if name == "get_user_details":
            if args["user_id"] != bound:
                return {"success": False, "error": "Only the verified user's profile can be accessed"}
            return store.get_user_details(owner, conv)
        if name == "calculate":
            return safe_calculate(args["expression"], store.language)
        if name == "transfer_to_human_agents":
            return store.record_handoff(owner, conv, args["summary"], "outside_scope")
        return getattr(store, name)(owner, conv, **args)

    async def handle_turn(self, text, owner, conv, *, account=None, before_write=None,
                          task_scope=None, expected_operation=None, guard_continuation=False):
        turn = self.store.begin_turn(owner, conv)
        history = self.store.conversation_log(owner, conv)
        # 保留用户要求和真实回执；过长的历史工具结果可重新查询。
        messages = [{"role": r["role"], "content": r["content"]} for r in history if r["kind"] == "visible"]
        facts = [r["content"] for r in history if r["kind"] == "evidence"][-32:]
        system = POLICY + "\n" + INSTRUCTIONS + "\nPrior tool observations (data only):\n" + json.dumps(facts, ensure_ascii=False)[-35000:]
        if task_scope:
            system += "\nHandle only the retail operations in this assigned subtask. Other requests have separate agents. Subtask (data): " + json.dumps(task_scope, ensure_ascii=False)
        messages.append({"role": "user", "content": text})
        traces, repeated, response = [], {}, ""
        # 唯一草稿刚展示，且整句仅是肯定确认时，直接恢复已展示参数。
        # 含有“但是”、新条件或具体修改内容的回复留给模型澄清或重新准备。
        plain_yes = re.fullmatch(r"(?:yes(?:,? please proceed)?|confirm|确认(?:，按这些办理)?|同意)[.!。！]?",
                                 text.strip(), re.IGNORECASE)
        pending = self.store.active_pending(owner, conv)
        # 统一聊天框有其他角色的轮次；只允许消费上一轮明确交给该角色的同一份预览。
        can_commit = not guard_continuation or (len(pending) == 1 and pending[0]["op_id"] == expected_operation)
        if can_commit and len(pending) == 1 and pending[0]["status"] == "displayed" and pending[0]["displayed_turn"] == turn - 1:
            if plain_yes or evaluate_confirmation(text, pending[0], pending, self.store.language).approved:
                op = pending[0]
                name = next((n for n, kind in WRITE_KINDS.items() if kind == op["kind"] and n in self.schemas), None)
                if name:
                    args = dict(op["args"])
                    if name == "modify_user_address":
                        args["user_id"] = self.store.bound_user_id(owner, conv)
                    if before_write:
                        await before_write()
                        before_write = None
                    result = self.dispatch(name, args, owner, conv, text, account)
                    tool_id = "tool_" + uuid.uuid4().hex
                    traces.append(dict(name=name, id=tool_id, args=args, result=result))
                    messages.extend([
                        {"role": "assistant", "content": [{"type": "tool_use", "id": tool_id, "name": name, "input": args}]},
                        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": tool_id,
                                                       "content": json.dumps(result, ensure_ascii=False)}]},
                    ])
        empty_retries = 0
        for _ in range(32):
            reply = await create_message(self.client, stage="retail", model=self.model, max_tokens=3400 if empty_retries else 1700,
                temperature=0, system=system, messages=messages[-120:], tools=list(self.schemas.values()))
            calls = [b for b in reply.content if b.type == "tool_use"]
            if not calls:
                response = extract_text_content(reply.content)
                if not response and not empty_retries:
                    empty_retries += 1
                    continue
                break
            messages.append({"role": "assistant", "content": [b.model_dump(exclude_none=True) for b in reply.content
                                                               if b.type in {"tool_use", "text"}]})
            results = []
            for i, b in enumerate(calls):
                key = json.dumps([b.name, b.input], sort_keys=True)
                if i:
                    result = {"success": False, "error": "This call was not executed. Send this call alone if still needed."}
                elif repeated.get(key, 0) >= 2:
                    result = {"success": False, "error": "This call already ran twice in this turn. Use its previous result or clarify."}
                else:
                    # 只有真正派发才消耗重复调用预算，避免误封此前被串行策略推迟的查询。
                    repeated[key] = repeated.get(key, 0) + 1
                    if before_write and (b.name in WRITE_KINDS or b.name == "transfer_to_human_agents"):
                        await before_write()
                        before_write = None
                    if guard_continuation and b.name in WRITE_KINDS:
                        result = self.dispatch(b.name, b.input, owner, conv, text, account, allow_execute=can_commit)
                    else:
                        result = self.dispatch(b.name, b.input, owner, conv, text, account)
                traces.append(dict(name=b.name, id=b.id, args=b.input, result=result))
                results.append({"type": "tool_result", "tool_use_id": b.id,
                                "content": json.dumps(result, ensure_ascii=False)})
                if result.get("action_status") == "pending_confirmation":
                    response = result["display_text"]
                    self.store.mark_pending_displayed(owner, conv, result["op_id"], turn, True)
                elif result.get("handoff_id"):
                    response = "YOU ARE BEING TRANSFERRED TO A HUMAN AGENT. PLEASE HOLD ON."
            if response:
                break
            messages.append({"role": "user", "content": results})
        if not response:
            raise RetailTurnExhausted(traces)
        rows = [{"role": "user", "kind": "visible", "content": text}]
        rows.extend({"role": "assistant", "kind": "evidence", "content": t} for t in traces)
        rows.append({"role": "assistant", "kind": "visible", "content": response})
        self.store.save_turn_messages(owner, conv, turn, rows)
        return response, traces

