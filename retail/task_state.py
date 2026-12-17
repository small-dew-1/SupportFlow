"""用户目标与真实执行状态分开保存。任务清单只用于提醒，不授予任何写权限。"""
import re

from retail.retail_domain import WRITE_KINDS, canonical_args

ORDER = re.compile(r"#?W\d{4,}", re.I)
ACTIONS = {
    "cancel": r"\bcancel\b|取消订单",
    "return": r"\breturn(?:ing)?\b|退货|退掉",
    "exchange": r"\b(?:exchange|swap)\b|换货",
    "modify_address": r"(?:change|update|correct|modify).{0,30}address|改.{0,6}地址",
    "modify_items": r"(?:change|switch|modify|replace).{0,40}(?:item|variant|size|color|model|to a |to the )|修改商品|换成",
    "modify_payment": r"(?:change|switch|modify).{0,15}payment method|更换支付",
}
QUESTIONS = {
    "prices": r"(?:list|show|options|variants).{0,55}prices|(?:各款|分别|列出).{0,15}价格",
    "availability": r"how many.{0,60}(?:available|options|variants)|多少.{0,12}(?:款|种)",
    "tracking": r"tracking (?:number|id|code)|物流单号|快递单号",
    "total": r"(?:order total|total (?:cost|price|amount)|how much.{0,30}total)|总价|总金额",
    "difference": r"(?:how much.{0,30}(?:save|difference)|price difference|差价|能省多少)",
}


class RetailTaskState:
    def __init__(self, goals, turn):
        self.goals = goals
        self.turn = turn

    @property
    def open(self):
        return [g for g in self.goals if g["status"] in {"identified", "displayed", "blocked"}]

    def add(self, kind, oid="", source="user"):
        for g in self.open:
            if (g["kind"], g["order_id"]) == (kind, oid):
                return g
        goal = dict(kind=kind, order_id=oid, turn=self.turn, source=source, status="identified")
        self.goals.append(goal)
        return goal

    def identify(self, text):
        # 按子句绑定显式订单，无法唯一定位时保留未绑定目标，不能猜测商品范围。
        for part in re.split(r"[;\n。；!?？]|\band then\b|(?i:\band (?=cancel|return|exchange|modify|update))", text):
            ids = sorted({"#" + x.upper().lstrip("#") for x in ORDER.findall(part)})
            kinds = [k for k, pat in ACTIONS.items() if re.search(pat, part, re.I)]
            if "modify_address" in kinds and re.search(r"default|account|profile|默认", part, re.I):
                kinds.append("modify_user_address")
                if not ids and not re.search(r"order|订单", part, re.I):
                    kinds.remove("modify_address")
            if re.search(r"don't|do not|skip|never mind|不要|不用|先别", part, re.I):
                for g in self.open:
                    if g["kind"] in kinds and (not ids or g["order_id"] in ids):
                        g["status"] = "withdrawn"
                continue
            for k in kinds:
                for oid in (ids if len(kinds) == 1 and k != "modify_user_address" else []) or [""]:
                    self.add(k, oid)
            for k, pat in QUESTIONS.items():
                if re.search(pat, part, re.I):
                    self.add(k, ids[0] if len(ids) == 1 else "")

    def observe(self, call):
        kind = WRITE_KINDS.get(call["name"])
        if not kind:
            return
        raw, args = call["result"], call["args"]
        oid = raw.get("order_id") or args.get("order_id") or ""
        if isinstance(oid, str) and oid:
            oid = "#" + oid.upper().lstrip("#")
        else:
            oid = ""
        for g in self.open:
            if g["kind"] == kind and not g["order_id"] and oid:
                g["order_id"] = oid
                break
        goal = self.add(kind, oid, "tool")
        if not raw.get("success"):
            if goal["status"] != "displayed":
                goal["status"] = "blocked"
            return
        if raw.get("op_id") and raw.get("kind") == kind:
            status = raw.get("action_status")
            if status in {"pending_confirmation", "executed"}:
                goal.update(op_id=raw["op_id"], status="executed" if status == "executed" else "displayed",
                            args=canonical_args(kind, args))

    def snapshot(self):
        return [{k: g[k] for k in ("kind", "order_id", "turn", "status", "source")} for g in self.open]
