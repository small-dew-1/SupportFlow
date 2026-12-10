"""订单台账与退货资格规则。示例订单仅在显式启用时写入。"""
from datetime import datetime, timezone

from tickets.service import TicketError

DAY = 86400


def initialize(db):
    schema = """
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY, user_id TEXT NOT NULL,
            status TEXT NOT NULL, delivered_at INTEGER
        );
        CREATE INDEX IF NOT EXISTS orders_user ON orders(user_id, order_id);
        CREATE TABLE IF NOT EXISTS order_items (
            order_id TEXT NOT NULL REFERENCES orders(order_id), item_id TEXT NOT NULL,
            name TEXT NOT NULL, category TEXT NOT NULL, quantity INTEGER NOT NULL CHECK(quantity > 0),
            PRIMARY KEY(order_id, item_id)
        );
        CREATE TABLE IF NOT EXISTS order_payments (
            order_id TEXT PRIMARY KEY REFERENCES orders(order_id), method TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS gift_cards (user_id TEXT, method TEXT, PRIMARY KEY(user_id, method));
        CREATE TABLE IF NOT EXISTS retail_accounts (
            user_id TEXT PRIMARY KEY, email TEXT NOT NULL UNIQUE COLLATE NOCASE,
            full_name TEXT NOT NULL COLLATE NOCASE, zip_code TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS verified_sessions (
            user_id TEXT NOT NULL REFERENCES retail_accounts(user_id), conv_id TEXT NOT NULL,
            PRIMARY KEY(user_id, conv_id)
        );
        CREATE TABLE IF NOT EXISTS order_returns (
            draft_id TEXT PRIMARY KEY, user_id TEXT NOT NULL, conv_id TEXT NOT NULL, source TEXT NOT NULL,
            order_id TEXT NOT NULL REFERENCES orders(order_id), items TEXT NOT NULL, refund_method TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('draft','return requested','cancelled')), expires_at INTEGER NOT NULL,
            UNIQUE(user_id, conv_id, source)
        );
    """
    for statement in schema.strip().rstrip(";").split(";"):
        db.execute(statement)


def seed(db, now):
    """示例订单不会在重启时刷新签收日期或覆盖已有记录。"""
    examples = [
        ("SF1001", "u1001", "delivered", now - 4 * DAY, [
            ("BLUE", "蓝色 T 恤", "standard", 2), ("WHITE", "白色 T 恤", "standard", 1),
        ]),
        ("SF1002", "u1001", "delivered", now - 4 * DAY, [("GIFT", "特别商品礼盒", "special", 1)]),
        ("SF1003", "u1001", "processed", None, [("BAG", "帆布包", "standard", 1)]),
        ("SF2001", "u2001", "delivered", now - DAY, [("BLUE", "蓝色 T 恤", "standard", 1)]),
    ]
    for order_id, user, status, delivered_at, items in examples:
        inserted = db.execute("INSERT OR IGNORE INTO orders VALUES (?,?,?,?)",
                              (order_id, user, status, delivered_at))
        if inserted.rowcount:
            db.executemany("INSERT INTO order_items VALUES (?,?,?,?,?)",
                           [(order_id, *item) for item in items])


    # 为示例用户补充支付与身份资料；已有用户资料不会被覆盖。
    for user, name, postal in (("u1001", "Demo Chen", "100001"), ("u2001", "Demo Li", "200001")):
        db.execute("INSERT OR IGNORE INTO retail_accounts VALUES(?,?,?,?)",
                   (user, user + "@example.test", name, postal))
        db.execute("INSERT OR IGNORE INTO gift_cards VALUES(?,?)", (user, "gift-" + user))
    for order_id, user, *_ in examples:
        db.execute("INSERT OR IGNORE INTO order_payments SELECT order_id,? FROM orders WHERE order_id=? AND user_id=?",
                   ("card-" + user, order_id, user))


def order_details(db, user, order_id):
    row = db.execute("SELECT order_id,status,delivered_at FROM orders WHERE user_id=? AND order_id=?",
                     (user, order_id)).fetchone()
    if row is None:
        raise TicketError("未找到可访问的订单。")
    order = dict(row)
    if row["delivered_at"] is not None:
        order["delivered_at"] = datetime.fromtimestamp(row["delivered_at"], timezone.utc).isoformat()
    order["items"] = [dict(item) for item in db.execute(
        "SELECT item_id,name,category,quantity FROM order_items WHERE order_id=? ORDER BY item_id", (order_id,))]
    order["refund_methods"] = [r[0] for r in db.execute(
        "SELECT method FROM order_payments WHERE order_id=? UNION SELECT method FROM gift_cards WHERE user_id=?",
        (order_id, user))]
    return order


def eligibility(db, user, order_id, item_id, quantity):
    """官方退货条款依据订单状态与商品清单判断资格。"""
    row = db.execute("""SELECT o.status,i.quantity,i.name FROM orders o JOIN order_items i USING(order_id)
                        WHERE o.user_id=? AND o.order_id=? AND i.item_id=?""", (user, order_id, item_id)).fetchone()
    if row is None:
        raise TicketError("未找到可访问的订单商品。")
    reason = ""
    if row["status"] != "delivered":
        reason = "仅已签收（delivered）的订单可以申请退货。"
    elif type(quantity) is not int or not 1 <= quantity <= row["quantity"]:
        reason = "退货数量须在订单实际购买数量范围内。"
    return dict(eligible=not reason, reason=reason, clause_id="return.eligibility",
                remaining_quantity=row["quantity"] if row["status"] == "delivered" else 0, item_name=row["name"])
