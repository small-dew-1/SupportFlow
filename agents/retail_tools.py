"""订单和退货工具。身份从请求上下文获取，模型只能提供业务参数。"""
import asyncio
from dataclasses import replace

from agents.tools import make_tool
from tickets.service import TicketError
from orders.returns import OrderReturns
from orders.identity import require_verified


def retail_tools(service):
    returns = OrderReturns(service)

    async def recent(req, args):
        return {"success": True, "orders": await asyncio.to_thread(service.recent_orders, req.user_id)}

    async def order(req, args):
        try:
            result = await asyncio.to_thread(service.order, req.user_id, args["order_id"])
        except TicketError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "order": result}

    async def check(req, args):
        try:
            result = await asyncio.to_thread(service.check_return, req.user_id, **args)
        except TicketError as exc:
            return {"success": False, "error": str(exc)}
        return {"success": True, "eligibility": result}

    async def prepare(req, args):
        try:
            result = await asyncio.to_thread(returns.prepare, req.user_id, req.conv_id,
                                             req.client_request_id or req.request_id, **args)
        except TicketError as exc:
            return {"success": False, "error": str(exc)}
        req.order_return = result
        return {"success": True, "order_return": result}

    order_fields = {"order_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,80}$"}}
    return_fields = {
        **order_fields,
        "item_id": {"type": "string", "pattern": "^[A-Za-z0-9_-]{1,80}$"},
        "quantity": {"type": "integer", "minimum": 1},
    }
    # 成功准备草稿只给用户一个确认入口，实际提交由聊天 API 处理。
    specs = [
        (make_tool("list_recent_orders", "列出当前用户最近录入的五张订单。", {}, recent, read_only=True),
         ("order", "returns")),
        (make_tool("get_order_details", "查询当前用户订单、签收状态和商品编号。", order_fields, order,
                   ["order_id"], read_only=True), ("order", "returns")),
        (make_tool("check_return_eligibility", "核验当前订单商品、数量和适用退货政策。", return_fields, check,
                   list(return_fields), read_only=True), ("returns",)),
        (make_tool("prepare_return", "准备整单退货明细与退款去向，等待用户确认。",
                   {**order_fields, "items": {"type": "array", "minItems": 1, "maxItems": 100,
                     "items": {"type": "object", "properties": {k: return_fields[k] for k in ("item_id", "quantity")},
                               "required": ["item_id", "quantity"], "additionalProperties": False}},
                    "refund_method": {"type": "string", "minLength": 1, "maxLength": 100}},
                   prepare, ["order_id", "items", "refund_method"]), ("returns",)),
    ]

    def checked(handler):
        async def run(req, args):
            def verify_session():
                with service.read() as db:
                    require_verified(db, req.user_id, req.conv_id)
            try:
                await asyncio.to_thread(verify_session)
            except TicketError as exc:
                return {"success": False, "error": str(exc)}
            return await handler(req, args)
        return run

    return {spec.name: replace(spec, handler=checked(spec.handler), allowed_agents=roles) for spec, roles in specs}
