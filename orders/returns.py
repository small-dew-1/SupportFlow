"""订单退货草稿与提交。所有订单写入使用同一笔 SQLite 事务，不产生人工工单。"""
import json
import re
import time
import uuid

from tickets.service import TicketError
from orders.service import eligibility
from orders.identity import require_verified


def command(message):
    match = re.fullmatch(r"(确认退货|取消退货)\s+(R-[0-9A-F]{12})[。！!]?", message.strip(), re.I)
    if match:
        return ("submit" if match[1] == "确认退货" else "cancel", match[2].upper())


def receipt(row):
    if row["status"] == "draft":
        lines = "、".join(f"{item['item_id']} × {item['quantity']}" for item in row["items"])
        return (f"请核对退货订单 {row['order_id']}，商品：{lines}，退款去向：{row['refund_method']}。"
                f"30 分钟内回复「确认退货 {row['draft_id']}」或「取消退货 {row['draft_id']}」。")
    if row["status"] == "cancelled":
        return "退货草稿已取消。"
    return f"订单 {row['order_id']} 已申请退货，回执 {row['draft_id']}。"


def public(row):
    return {**{k: row[k] for k in ("draft_id", "order_id", "refund_method", "status")},
            "items": json.loads(row["items"])}


def normalized(items):
    if not isinstance(items, list) or not 1 <= len(items) <= 100:
        raise TicketError("请提供完整的退货商品清单。")
    quantities = {}
    for line in items:
        if not isinstance(line, dict) or not isinstance(line.get("item_id"), str):
            raise TicketError("退货商品格式无效。")
        key, qty = line["item_id"].strip().upper(), line.get("quantity")
        if not key or key in quantities or type(qty) is not int or qty < 1:
            raise TicketError("请按商品合并数量，每项数量须为正整数。")
        quantities[key] = qty
    return [{"item_id": k, "quantity": quantities[k]} for k in sorted(quantities)]


def validate(db, user, order_id, items, method):
    for line in items:
        result = eligibility(db, user, order_id, **line)
        if not result["eligible"]:
            raise TicketError(result["reason"])
    if not db.execute("""SELECT 1 FROM order_payments WHERE order_id=? AND method=?
                         UNION ALL SELECT 1 FROM gift_cards WHERE user_id=? AND method=?""",
                      (order_id, method, user, method)).fetchone():
        raise TicketError("退款去向须为订单原支付方式或当前用户已有的礼品卡。")


class OrderReturns:
    def __init__(self, store):
        self.store = store

    def prepare(self, user, conv, source, order_id, items, refund_method):
        lines = normalized(items)
        payload = json.dumps(lines, sort_keys=True)
        order_id, method = order_id.strip().upper(), refund_method.strip()
        if not source or not method:
            raise TicketError("缺少请求编号或退款方式。")
        with self.store.transaction() as db:
            require_verified(db, user, conv)
            row = db.execute("SELECT * FROM order_returns WHERE user_id=? AND conv_id=? AND source=?",
                             (user, conv, source)).fetchone()
            if row:
                if (row["order_id"], row["items"], row["refund_method"]) != (order_id, payload, method):
                    raise TicketError("同一请求的退货明细已变化，请重新发起。")
                return public(row)
            validate(db, user, order_id, lines, method)
            db.execute("""UPDATE order_returns SET status='cancelled'
                          WHERE user_id=? AND conv_id=? AND order_id=? AND status='draft'""", (user, conv, order_id))
            draft = "R-" + uuid.uuid4().hex[:12].upper()
            db.execute("""INSERT INTO order_returns(draft_id,user_id,conv_id,source,order_id,items,
                          refund_method,status,expires_at) VALUES(?,?,?,?,?,?,?,'draft',?)""",
                       (draft, user, conv, source, order_id, payload, method, int(time.time()) + 1800))
            return public(db.execute("SELECT * FROM order_returns WHERE draft_id=?", (draft,)).fetchone())

    def act(self, user, conv, action, identifier):
        with self.store.transaction() as db:
            require_verified(db, user, conv)
            row = db.execute("SELECT * FROM order_returns WHERE draft_id=? AND user_id=? AND conv_id=?",
                             (identifier, user, conv)).fetchone()
            if not row or action not in {"submit", "cancel"}:
                raise TicketError("未找到可操作的退货草稿。")
            status = "return requested" if action == "submit" else "cancelled"
            if row["status"] == status:
                return public(row)
            if row["status"] != "draft" or row["expires_at"] <= time.time():
                raise TicketError("退货草稿已失效。")
            if action == "submit":
                # 在获得写锁后重新核对，避免另一会话已提交或支付资料已变化。
                validate(db, user, row["order_id"], json.loads(row["items"]), row["refund_method"])
                db.execute("UPDATE orders SET status=? WHERE order_id=? AND user_id=?",
                           (status, row["order_id"], user))
            db.execute("UPDATE order_returns SET status=? WHERE draft_id=?", (status, identifier))
            return public(db.execute("SELECT * FROM order_returns WHERE draft_id=?", (identifier,)).fetchone())

