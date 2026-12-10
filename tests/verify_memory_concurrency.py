"""Use real Redis to check that prompt compaction cannot overwrite newer turns."""
import asyncio
import os
import uuid
from types import SimpleNamespace

from dotenv import load_dotenv

from memory.conversation_memory import MemoryManager, redis


async def main():
    load_dotenv()
    memory = MemoryManager.__new__(MemoryManager)
    memory._redis = redis.from_url(os.environ["REDIS_URL"], decode_responses=True)
    memory._model = "test"
    user, conv = "memory-test-" + uuid.uuid4().hex, "compaction"
    key = memory._wm_key(user, conv)
    started, resume = asyncio.Event(), asyncio.Event()

    async def generate(**kwargs):
        started.set()
        await resume.wait()
        return SimpleNamespace(content=[{"type": "text", "text": "有效摘要"}])

    memory._client = SimpleNamespace(messages=SimpleNamespace(create=generate))
    try:
        await memory.commit_turn(user, conv, "old", "历史" * 4000, {"response": "答复"}, archive=False)
        await memory.commit_turn(user, conv, "next", "补充", {"response": "收到"}, archive=False)
        snapshot = await memory._get_working_memory(user, conv)
        task = asyncio.create_task(memory._compact_context(snapshot, "继续"))
        await asyncio.wait_for(started.wait(), 3)
        await memory.commit_turn(user, conv, "new", "更新", {"response": "新回复"}, archive=False)
        resume.set()
        _, summary = await task
        assert summary == "有效摘要"
        messages = await memory._get_working_memory(user, conv)
        assert messages[:4] == snapshot
        assert [m.content for m in messages[-2:]] == ["更新", "新回复"]
        print("PASS: temporary compaction leaves the Redis history intact")
    finally:
        await memory._redis.delete(key, *(memory.receipt_key(user, conv, rid) for rid in ("old", "next", "new")))
        await memory._redis.aclose()


if __name__ == "__main__":
    asyncio.run(main())
