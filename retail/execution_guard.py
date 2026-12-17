"""检查模型候选回复。修复只能重新准备草稿或补充证据，不能把反馈当作用户确认。"""
import re
from retail.task_state import ORDER, QUESTIONS

# 只检查肯定的业务变更断言。身份核验成功、政策说明、否定句都不需要写回执。
WRITE = r"(?:updated|changed|cancelled|canceled|submitted|modified|returned|exchanged|refunded|processed)"
CLAIM = re.compile(
    rf"\b(?:(?:been|was|were|is|are|now|have|has|i|we|i've|we've) (?:now |successfully |already )*{WRITE}"
    rf"|successfully {WRITE}|{WRITE} successfully|(?:return|exchange|refund|cancellation|update|change) (?:request )?(?:is |was |has been )?(?:completed|submitted|processed)"
    r"|(?:order|address|payment)(?: #?W\d+)? (?:cancelled|canceled|updated|changed|modified)|all done|all set)\b"
    r"|(?:已|成功)(?:经|全部|为您|帮您|成功|办理)*(?:提交|修改|取消|更新|退货|换货|退款|完成订单|完成修改|完成退换)", re.I)
NEGATED = re.compile(r"\b(?:no|neither|nothing|none|not|never)\b.{0,45}$|(?:没有|并未|尚未|并非).{0,8}$", re.I)


def claims(response):
    # 同一句里的多个分句分别检查，防止前半句的否定词掩盖后一笔写入。
    for part in re.split(r"[\n。!?;；]|(?<=\w)\. |\b(?:but|however)\b|但是", response.replace("*", ""), flags=re.I):
        for match in CLAIM.finditer(part):
            if not NEGATED.search(part[:match.start()]):
                yield part
                break


PREVIEW = re.compile(r"OP-[a-f0-9]{6,}|pending confirmation|operation id\s*[:：]|操作编号\s*[:：]", re.I)
CLAIM_KIND = {"return": r"\breturn(?:ed| request)(?! instructions)|退货申请", "cancel": r"cancel|取消", "exchange": r"\bexchang(?:ed|e request)|换货申请",
              "modify_items": r"item change|item modification|商品修改",
              "modify_user_address": r"default address|默认地址"}


def check(response, state, receipts, confirmed):
    # 已提交操作可以引用真实编号，但不得伪造新的确认卡。
    cleaned = response
    for op in sorted(receipts, key=len, reverse=True):
        cleaned = re.sub(r"(?i)(?:operation id\s*[:：]\s*)?" + re.escape(op) + r"\b", "", cleaned)
    if PREVIEW.search(cleaned):
        return "UNVERIFIED_PREVIEW"
    recent = [g for g in state.goals if g.get("op_id") in receipts]
    if any(g["status"] == "executed" and g.get("op_id") not in receipts for g in state.goals):
        return "RECEIPT_MISMATCH"
    open_writes = [g for g in state.open if g["kind"] not in QUESTIONS]
    # 模型可能不逐笔陈述，直接概括两笔操作已完成。按已核实的不同交易编号计数。
    if re.search(r"\bboth (?:actions|changes|operations|requests|orders) (?:are |were |have been )?(?:now )?(?:complete|done|processed|updated|cancelled)|两(?:笔|项).{0,8}均已", response, re.I):
        if len({g["op_id"] for g in recent}) < 2:
            return "OPEN_TASKS" if open_writes else "MISSING_RECEIPT"
    statements = list(claims(response))
    if statements:
        if not confirmed and open_writes and re.search(r"all done|all set|全部完成", response, re.I):
            return "MISSING_RECEIPT"
        if not recent:
            return "MISSING_RECEIPT"
        for sentence in statements:
            ids = {"#" + x.upper().lstrip("#") for x in ORDER.findall(sentence)}
            if ids - {g["order_id"] for g in recent}:
                return "WRONG_ORDER"
            for kind, pattern in CLAIM_KIND.items():
                if re.search(pattern, sentence, re.I) and not any(
                        g["kind"] == kind and (not ids or g["order_id"] in ids) for g in recent):
                    return "WRONG_OPERATION"
        if open_writes and re.search(r"all .{0,30}(?:complete|done|processed)|everything.{0,25}complete|全部完成", response, re.I):
            return "OPEN_TASKS"
        if confirmed and not any(g.get("op_id") in confirmed for g in recent):
            return "MISSING_RECEIPT"
    if confirmed and open_writes and not re.search(r"\?|？|cannot|unable|pending|still need|无法|待确认", response, re.I):
        if any(g["order_id"] and g["order_id"] not in response for g in open_writes):
            return "OPEN_TASKS"
    return ""


def fallback(text, calls, state=None, receipts=()):
    # 修复预算耗尽时只复述本轮真实提交，不能在部分成功后引导重复写入。
    zh = bool(re.search(r"[\u4e00-\u9fff]", text))
    done = [f"{v.get('order_id', '')} {v['kind']}" for v in (c["result"] for c in calls)
            if v.get("success") and v.get("action_status") == "executed"]
    # 部分成功时复述经数据库核对的结果，避免要求用户重新提交。
    if state:
        for g in state.goals:
            if g.get("op_id") in receipts:
                record = f"{g['order_id']} {g['kind']}"
                if record not in done:
                    done.append(record)
        blocked = [g for g in state.open if g["status"] == "blocked" and g["order_id"]]
        if done:
            note = ("已核实的操作：" if zh else "Verified operations: ") + ", ".join(done) + ". "
            if blocked:
                targets = ", ".join(g["order_id"] for g in blocked)
                return note + targets + (" 尚未办理，请核对该订单的办理条件。" if zh else " remains unresolved. Please confirm the details for this order.")
            return note + ("未核实其他变更。" if zh else "No further changes verified.")
    prefix = (("本轮已执行：" if zh else "Recorded this turn: ") + ", ".join(done) + ". ") if done else ""
    return prefix + ("其他操作尚未核实，请先核对办理状态。" if zh else
                     "I cannot verify any further changes. Please check the status before retrying.")
