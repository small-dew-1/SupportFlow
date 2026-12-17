"""仅在单一诉求且真实执行成功时直接回复，无法确定时继续原模型循环。"""
import re

_ACTIONS = {
    "return": (r"\breturns?\b|退货|退掉", "Return requested", "已提交退货申请"),
    "exchange": (r"\b(?:exchange|swap)s?\b|换货", "Exchange requested", "已提交换货申请"),
    "cancel": (r"\bcancel(?:lation)?\b|取消订单", "Order cancelled", "订单已取消"),
    "modify_address": (r"shipping address|delivery address|收货地址", "Shipping address updated", "收货地址已更新"),
    "modify_payment": (r"change (?:the |my )?payment method|更换支付方式", "Payment method updated", "支付方式已更新"),
}
_EXTRA = re.compile(
    r"[?？]|\b(?:also|and then|another|other orders?|orders|both|multiple|after that|first|"
    r"what|when|how|why|where|which|tell me|check|confirm whether|list|price|total|balance|"
    r"cheapest|tracking|status|if|unless|instead|default|profile|different size|change items)\b"
    r"|另外|同时|然后|还有|两笔|多个|查询|多少|如果|默认|改规格|以及", re.I)


def confirmation_reply(text, history, op, result, task_scope):
    # 调用方已完成唯一草稿、前一轮展示和确认校验。此处再次核对回执，不能用草稿推断成功。
    kind = op["kind"]
    oid = result.get("order_id")
    if (task_scope or kind not in _ACTIONS or not oid or not result.get("success")
            or result.get("action_status") != "executed" or result.get("kind") != kind
            or result.get("op_id") != op["op_id"] or oid != op["args"].get("order_id")
            or not re.fullmatch(r"(?:yes(?:,? please proceed(?: as listed)?)?|confirm|确认|同意)[.!。！]?",
                                text.strip(), re.I)):
        return ""
    users = []
    for row in history:
        if row["role"] == "user":
            users.append(row["content"])
        elif row["kind"] == "evidence":
            previous = row["content"]["result"]
            if previous.get("op_id") and previous["op_id"] != op["op_id"]:
                return ""
    request = "\n".join(users)
    # 不确定是否还有待答问题、额外订单或其他任务时，保留模型总结路径。
    intents = {k for k, (pattern, _, _) in _ACTIONS.items() if re.search(pattern, request, re.I)}
    if (intents != {kind} or _EXTRA.search(request)
            or any(ref.upper() != oid.upper().lstrip("#") for ref in re.findall(r"\bW\d+\b", request, re.I))):
        return ""
    if kind in {"return", "exchange"} and len(op["args"].get("item_ids", [])) != 1:
        return ""
    _, en, zh = _ACTIONS[kind]
    chinese = bool(re.search(r"[\u4e00-\u9fff]", text))
    if chinese:
        reply = f"订单 {oid}：{zh}。"
        if kind in {"return", "exchange"}:
            reply += "请留意后续邮件中的寄回指引。"
        return reply + "还需要其他帮助吗？"
    reply = f"{en} for {oid}."
    if kind in {"return", "exchange"}:
        reply += " Please watch for an email with return instructions."
    return reply + " Is there anything else I can help with?"
