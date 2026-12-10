from concurrent.futures import ThreadPoolExecutor

import pytest

from tickets.service import TicketError, TicketService


def test_concurrent_submit_survives_restart(tmp_path):
    path = tmp_path / "tickets.db"
    service = TicketService(path)
    draft = service.prepare("u", "c", "r", "A", "重复扣款")
    assert draft == service.prepare("u", "c", "r", "A", "重复扣款")
    def submit(_):
        return service.act("u", "c", "submit", draft["draft_id"])
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(submit, range(8)))
    assert len({r["ticket_no"] for r in results}) == 1
    number = results[0]["ticket_no"]
    assert TicketService(path).act("u", "new", "lookup", number) == results[0]
    with pytest.raises(TicketError):
        service.act("other", "c", "lookup", number)


def test_replacement_cancellation_and_expiry(tmp_path, monkeypatch):
    service = TicketService(tmp_path / "tickets.db")
    def prepare(key):
        return service.prepare("u", "c", key, key, "用户反馈")["draft_id"]
    first, second = prepare("A"), prepare("B")
    with pytest.raises(TicketError):
        service.act("u", "c", "submit", first)
    with pytest.raises(TicketError):
        service.act("u", "wrong", "submit", second)
    service.act("u", "c", "cancel", second)
    with pytest.raises(TicketError):
        service.act("u", "c", "submit", second)
    monkeypatch.setattr("tickets.service.time.time", lambda: 1000)
    expired = prepare("C")
    monkeypatch.setattr("tickets.service.time.time", lambda: 2801)
    with pytest.raises(TicketError):
        service.act("u", "c", "submit", expired)
