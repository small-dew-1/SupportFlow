from concurrent.futures import ThreadPoolExecutor

import pytest

from orders.identity import credentials, verify
from orders.returns import OrderReturns
from tickets.service import TicketError, TicketService


@pytest.fixture
def service(tmp_path):
    return TicketService(tmp_path / "retail.db", seed_orders=True)


def prepare(service, conv, source, *, method="card-u1001", items=None):
    return OrderReturns(service).prepare("u1001", conv, source, "SF1001",
        items or [{"item_id": "BLUE", "quantity": 2}, {"item_id": "WHITE", "quantity": 1}], method)


def authenticate(store, conv):
    verify(store, "u1001", conv, credentials("核验身份 Demo Chen 100001"))


def test_identity_scope_and_policy(service):
    with pytest.raises(TicketError, match="核验"):
        prepare(service, "c", "1")
    with pytest.raises(TicketError, match="无法核验"):
        verify(service, "u2001", "c", credentials("核验身份 u1001@example.test"))
    with pytest.raises(TicketError, match="未找到可访问"):
        service.order("u2001", "SF1001")
    with service.transaction() as db:
        db.execute("UPDATE orders SET delivered_at=0 WHERE order_id='SF1002'")
    assert service.check_return("u1001", "SF1002", "GIFT", 1)["eligible"]
    assert not service.check_return("u1001", "SF1003", "BAG", 1)["eligible"]


def test_independent_returns_and_manual_claim(service):
    authenticate(service, "c")
    with pytest.raises(TicketError, match="退款去向"):
        prepare(service, "c", "wrong", method="gift-u2001")
    claim = service.prepare("u1001", "c", "same", "SF1001", "我申诉客服处理不当")
    draft = prepare(service, "c", "same")
    assert draft == prepare(service, "c", "same")
    new = prepare(service, "c", "replace", method="gift-u1001")
    with pytest.raises(TicketError, match="失效"):
        OrderReturns(service).act("u1001", "c", "submit", draft["draft_id"])
    ticket = service.act("u1001", "c", "submit", claim["draft_id"])
    assert ticket["status"] == "pending_review"
    assert service.order("u1001", "SF1001")["status"] == "delivered"
    submitted = OrderReturns(service).act("u1001", "c", "submit", new["draft_id"])
    assert submitted["status"] == service.order("u1001", "SF1001")["status"] == "return requested"
    assert submitted["items"] == new["items"] and submitted["refund_method"] == "gift-u1001"
    reopened = TicketService(service.path)
    assert OrderReturns(reopened).act("u1001", "c", "submit", new["draft_id"]) == submitted
    assert reopened.act("u1001", "c", "lookup", ticket["ticket_no"]) == ticket
    with service.read() as db:
        assert db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 1


def test_racing_confirmations_apply_once_without_creating_tickets(service):
    def submit(conv):
        try:
            return OrderReturns(service).act("u1001", conv, "submit", ids[conv])["status"]
        except TicketError:
            return "rejected"
    ids = {}
    for conv in ("c1", "c2"):
        authenticate(service, conv)
        ids[conv] = prepare(service, conv, "draft")["draft_id"]
    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(submit, ids)) == ["rejected", "return requested"]
    with service.read() as db:
        assert db.execute("SELECT COUNT(*) FROM tickets").fetchone()[0] == 0

