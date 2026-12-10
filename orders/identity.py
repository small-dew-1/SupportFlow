"""零售会话核验。凭据只来自本轮用户输入；模型不能替用户核验。"""
import re

from tickets.service import TicketError


def credentials(message):
    match = re.fullmatch(r"核验身份\s+([^\s@]+@[^\s@]+)", message.strip())
    if match:
        return {"email": match[1]}
    match = re.fullmatch(r"核验身份\s+(.{1,100}?)\s+(\d{5,6})", message.strip())
    if match:
        return {"name": match[1], "zip": match[2]}


def verify(store, user, conv, fields):
    with store.transaction() as db:
        if "email" in fields:
            row = db.execute("SELECT user_id FROM retail_accounts WHERE email=?", (fields["email"],)).fetchone()
        else:
            rows = db.execute("SELECT user_id FROM retail_accounts WHERE full_name=? AND zip_code=?",
                              (fields["name"], fields["zip"])).fetchall()
            row = rows[0] if len(rows) == 1 else None
        if not row or row[0] != user:
            raise TicketError("无法核验当前账户，请核对邮箱或姓名及邮编。")
        db.execute("INSERT OR IGNORE INTO verified_sessions VALUES(?,?)", (user, conv))


def require_verified(db, user, conv):
    if not db.execute("SELECT 1 FROM verified_sessions WHERE user_id=? AND conv_id=?", (user, conv)).fetchone():
        raise TicketError("查询或办理订单前，请回复「核验身份 邮箱」或「核验身份 姓名 邮编」。")

