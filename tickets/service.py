"""SQLite-backed billing applications. Each operation owns its connection."""
import re
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path


class TicketError(ValueError):
    pass


def command(message):
    text = message.strip().rstrip("。！？!?").strip()
    match = re.fullmatch(r"(确认提交|取消提交)\s*(D-[0-9A-F]{12})", text, re.I)
    if match:
        return ("submit" if match[1] == "确认提交" else "cancel", match[2].upper())
    match = re.fullmatch(r"(?:请|帮我)?(?:查询|查一下|查)\s*工单\s*(T-[0-9A-F]{12})(?:的?(?:状态|进度))?", text, re.I)
    if match:
        return "lookup", match[1].upper()


class TicketService:
    def __init__(self, path, *, seed_orders=False):
        from orders.service import initialize, seed

        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS tickets (
                draft_id TEXT PRIMARY KEY, ticket_no TEXT UNIQUE,
                user_id TEXT NOT NULL, conv_id TEXT NOT NULL, source_request_id TEXT NOT NULL,
                category TEXT NOT NULL DEFAULT 'billing', order_ref TEXT NOT NULL, summary TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('draft','pending_review','cancelled')),
                created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, submitted_at INTEGER,
                UNIQUE(user_id, conv_id, source_request_id))""")
            initialize(db)
            if seed_orders:
                seed(db, int(time.time()))

    @contextmanager
    def transaction(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE")
            yield db

    @staticmethod
    def public(row, db):
        result = {key: row[key] for key in ("draft_id", "ticket_no", "order_ref", "summary", "status")}
        if row["category"] == "returns":
            line = db.execute("SELECT order_id,item_id,quantity,policy_version FROM return_lines WHERE draft_id=?",
                              (row["draft_id"],)).fetchone()
            result.update(category="returns", return_item=dict(line))
        return result

    @contextmanager
    def read(self):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            db.execute("BEGIN")
            yield db

    def order(self, user, order_id):
        from orders.service import order_details

        with self.read() as db:
            return order_details(db, user, order_id.strip().upper())

    def recent_orders(self, user):
        with self.read() as db:
            return [dict(row) for row in db.execute(
                "SELECT order_id,status FROM orders WHERE user_id=? ORDER BY rowid DESC LIMIT 5", (user,))]

    def check_return(self, user, order_id, item_id, quantity):
        from orders.service import eligibility

        with self.read() as db:
            return eligibility(db, user, order_id.strip().upper(), item_id.strip().upper(), quantity)

    def prepare(self, user, conv, source, order, summary):
        order, summary = order.strip(), summary.strip()
        if not source or not summary or len(summary) > 500 or len(order) > 80:
            raise TicketError("请提供有效的申诉摘要和订单参考。")
        with self.transaction() as db:
            row = db.execute("SELECT * FROM tickets WHERE user_id=? AND conv_id=? AND source_request_id=?",
                             (user, conv, source)).fetchone()
            if row:
                if (row["category"], row["order_ref"], row["summary"]) != ("billing", order, summary):
                    raise TicketError("同一请求已准备另一份草稿，请重新核对。")
                return self.public(row, db)
            db.execute("UPDATE tickets SET status='cancelled' WHERE user_id=? AND conv_id=? AND category='billing' AND status='draft'",
                       (user, conv))
            draft = "D-" + uuid.uuid4().hex[:12].upper()
            now = int(time.time())
            db.execute("""INSERT INTO tickets(draft_id,user_id,conv_id,source_request_id,order_ref,summary,
                       status,created_at,expires_at) VALUES(?,?,?,?,?,?,'draft',?,?)""",
                       (draft, user, conv, source, order, summary, now, now + 1800))
            return self.public(db.execute("SELECT * FROM tickets WHERE draft_id=?", (draft,)).fetchone(), db)

    def act(self, user, conv, action, identifier):
        if action == "lookup":
            with self.read() as db:
                row = db.execute("SELECT * FROM tickets WHERE user_id=? AND ticket_no=?", (user, identifier)).fetchone()
                if not row:
                    raise TicketError("未找到可访问的工单。")
                return self.public(row, db)
        with self.transaction() as db:
            row = db.execute("SELECT * FROM tickets WHERE user_id=? AND conv_id=? AND draft_id=?",
                             (user, conv, identifier)).fetchone()
            if not row or action not in {"submit", "cancel"}:
                raise TicketError("未找到可操作的草稿。")
            if action == "submit" and row["status"] == "pending_review":
                return self.public(row, db)
            if action == "cancel" and row["status"] == "cancelled":
                return self.public(row, db)
            now = int(time.time())
            if row["status"] != "draft" or row["expires_at"] <= now:
                raise TicketError("该草稿已失效或已处理。")
            if action == "cancel":
                db.execute("UPDATE tickets SET status='cancelled' WHERE draft_id=?", (identifier,))
            else:
                if row["category"] == "returns":
                    raise TicketError("旧版退货草稿已停用，请通过订单退货重新核对明细。")
                number = "T-" + uuid.uuid4().hex[:12].upper()
                db.execute("UPDATE tickets SET status='pending_review',ticket_no=?,submitted_at=? WHERE draft_id=?",
                           (number, now, identifier))
            return self.public(db.execute("SELECT * FROM tickets WHERE draft_id=?", (identifier,)).fetchone(), db)


def receipt(ticket):
    if ticket["status"] == "draft":
        draft = ticket["draft_id"]
        return (f"申诉草稿（订单参考：{ticket['order_ref'] or '未提供'}）：{ticket['summary']}。"
                f"请在 30 分钟内回复「确认提交 {draft}」，或回复「取消提交 {draft}」。")
    if ticket["status"] == "cancelled":
        return "该草稿已取消。"
    return f"工单 {ticket['ticket_no']} 已登记，当前状态为待核查。"
