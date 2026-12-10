import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import chromadb
import fakeredis.aioredis
import pytest
import pytest_asyncio

from memory.conversation_memory import MemoryManager, Message, MsgRole
from memory.memory_schema import TurnMemoryDelta


class FixedEmbedding:
    """Stable vectors exercise the real Chroma filters without downloading a model."""

    def __call__(self, input):
        return [[1.0, 0.0] for _ in input]


@pytest_asyncio.fixture
async def memory(tmp_path):
    manager = MemoryManager.__new__(MemoryManager)
    manager._redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    client = chromadb.PersistentClient(path=str(tmp_path))
    manager._episodic = client.create_collection("episodic", embedding_function=FixedEmbedding())
    manager._profile = client.create_collection("user_profile", embedding_function=FixedEmbedding())
    yield manager
    await manager._redis.aclose()


def delta(document, key, *, mode="replace", kind="fact", confidence=0.99, profile=None):
    return TurnMemoryDelta.model_validate({
        "episodes": [{"document": document, "memory_key": key,
                      "memory_type": kind, "write_mode": mode, "confidence": confidence}],
        "profile_patches": profile or [],
    })


async def commit(memory, request_id, message, **response):
    await memory.commit_turn("u", "c", request_id, message, {"response": "收到", **response},
                             state={"entities": {"order_id": ["A1"]}})


@pytest.mark.asyncio
async def test_same_turn_extraction_drives_conflict_history_and_profile(memory):
    count = "order/A1/reported_charge_count"
    amount = "order/A1/reported_unit_amount"
    color = "preference/primary_color"
    memory._extract_turn_memory = AsyncMock(side_effect=[
        delta("订单 A1 被扣两笔", count),
        delta("订单 A1 每笔 99 元", amount),
        delta("订单 A1 更正为三笔", count),
        delta("当前首选蓝色", color, profile=[{"key": "primary_color", "value": "蓝色", "mode": "set"}]),
        delta("当前首选红色", color, profile=[{"key": "primary_color", "value": "红色", "mode": "set"}]),
    ])
    for index, message in enumerate(["两笔", "每笔 99 元", "其实三笔", "首选蓝色", "现在首选红色"]):
        await commit(memory, str(index), message)
    assert await memory._redis.llen(memory.ARCHIVE_QUEUE) == 5
    for _ in range(5):
        assert await memory._archive_next_turn()
    assert not await memory._archive_next_turn()
    assert memory._extract_turn_memory.await_count == 5
    for key, old, new in [(count, "两笔", "三笔"), (color, "蓝色", "红色")]:
        versions = await memory._episode_versions("u", key)
        active = next(item for item in versions if item["status"] == "active")
        expired = next(item for item in versions if item["status"] == "expired")
        assert len(versions) == 2 and old in expired["document"] and new in active["document"]
        assert expired["expired_at"] == active["stated_at"]
    assert len(await memory._episode_versions("u", amount, "active")) == 1
    assert await memory._get_profile("u") == {"primary_color": "红色"}
    assert await memory._get_profile("other") == {}
    assert await memory._search_episodic("other", "c", "之前说了什么") == []
    prompt = (await memory.get_context("u", "new", "我最初说了什么")).to_prompt_text()
    assert "三笔" in prompt and "两笔" in prompt and "已被替代" in prompt


@pytest.mark.asyncio
async def test_retry_reuses_extraction_and_repairs_expiration(memory, monkeypatch):
    key = "order/A1/reported_charge_count"
    memory._extract_turn_memory = AsyncMock(side_effect=[delta("两笔", key), delta("三笔", key)])
    await commit(memory, "first", "两笔")
    await memory._archive_next_turn()
    await commit(memory, "second", "其实三笔")
    update = memory._episodic.update

    def fail(**kwargs):
        raise RuntimeError("temporarily unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(memory._episodic, "update", fail)
        with pytest.raises(RuntimeError):
            await memory._archive_next_turn()
    assert len(await memory._episode_versions("u", key, "active")) == 2
    await memory._archive_next_turn()
    assert memory._extract_turn_memory.await_count == 2
    assert memory._episodic.update == update
    assert len(await memory._episode_versions("u", key)) == 2
    assert [item["document"] for item in await memory._episode_versions("u", key, "active")] == ["三笔"]


@pytest.mark.asyncio
async def test_ticket_action_uses_receipt_and_is_idempotent(memory):
    memory._extract_turn_memory = AsyncMock()
    ticket = {"draft_id": "D-123", "ticket_no": "T-123", "order_ref": "A1", "status": "pending_review"}
    await commit(memory, "one", "确认提交 D-123", intent="ticket_submit", ticket=ticket)
    await commit(memory, "two", "确认提交 D-123", intent="ticket_submit", ticket=ticket)
    await memory._archive_next_turn()
    await memory._archive_next_turn()
    memory._extract_turn_memory.assert_not_awaited()
    records = await memory._episode_versions("u", "ticket/T-123/submitted")
    assert len(records) == 1 and records[0]["memory_type"] == "action"


@pytest.mark.asyncio
async def test_compaction_is_temporary(memory):
    memory.RECENT_CHAR_BUDGET = 2000
    memory._model = "test"
    create = AsyncMock(return_value=SimpleNamespace(content=[{"type": "text", "text": "临时摘要"}]))
    memory._client = SimpleNamespace(messages=SimpleNamespace(create=create))
    await commit(memory, "first", "旧消息" * 1000)
    await commit(memory, "second", "最新陈述")
    before = await memory._redis.lrange(memory._wm_key("u", "c"), 0, -1)
    context = await memory.get_context("u", "c", "继续")
    assert context.summary == "临时摘要"
    assert [(item.role, item.content) for item in context.recent_messages] == [
        (MsgRole.USER, "最新陈述"), (MsgRole.ASSISTANT, "收到"),
    ]
    assert await memory._redis.lrange(memory._wm_key("u", "c"), 0, -1) == before
    assert "临时摘要" not in json.dumps(await memory._redis.lrange(memory.ARCHIVE_QUEUE, 0, -1), ensure_ascii=False)
