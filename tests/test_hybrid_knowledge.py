import asyncio
from unittest.mock import AsyncMock

from tooling.knowledge_base import KnowledgeBase
from tooling.lexical_index import LexicalIndex


class Collection:
    def __init__(self):
        self.text = "登录失败 401"

    def count(self):
        return 1

    def get(self, **kwargs):
        return {"ids": ["lex"], "documents": [self.text], "metadatas": [{"title": "登录"}]}


def test_persistent_index_reuse_replace_and_hybrid(tmp_path):
    source = Collection()
    path = tmp_path / "fts.sqlite3"
    LexicalIndex(path).sync(source)
    index = LexicalIndex(path)
    original = path.read_bytes()
    index.sync(source)
    assert original == path.read_bytes()
    kb = KnowledgeBase.__new__(KnowledgeBase)
    kb._lexical = index
    kb.search = lambda q, k: [{"chunk_id": "dense", "score": .8}]
    hits = asyncio.run(kb.search_async("401", 5))
    assert {r["chunk_id"] for r in hits} == {"lex", "dense"}
    assert all(round(r["rrf_score"], 6) == round(1 / 61, 6) for r in hits)
    kb.search = lambda q, k: [{"chunk_id": "lex", "score": .75}]
    hit, = asyncio.run(kb.search_async("401", 5))
    assert hit["score"] == .75 and hit["rrf_score"] == round(2 / 61, 8)
    source.text = "改为 403"
    index.sync(source)
    assert not index.search("401", 5)
    assert index.search("403", 5)[0]["score"] is None


def test_knowledge_pipeline_skips_rewrite_caches_and_reranks():
    from tooling.tool_manager import MCPToolManager, Tool

    async def run():
        manager = MCPToolManager(api_key="test")
        hits = [{"content": "甲"}, {"content": "乙"}]
        manager.register(Tool(name="knowledge_search", description="知识库", handler=AsyncMock(return_value=hits),
                              schema={"type": "object"}, cache_ttl=60))
        manager.rewrite_query = AsyncMock(side_effect=AssertionError)
        manager._rerank_with_status = AsyncMock(return_value=(hits[::-1], True))
        try:
            assert (await manager.search_knowledge("退款")).data == hits[::-1]
            assert (await manager.search_knowledge("退款")).cached
            manager._rerank_with_status.assert_awaited_once_with("退款", hits, 5, knowledge=True)
            manager.rewrite_query.assert_not_awaited()
        finally:
            await manager._client.close()
    asyncio.run(run())


def test_wide_pool_reaches_reranker_without_changing_final_limit():
    from types import SimpleNamespace
    from tooling.lexical_index import RERANK_CANDIDATES
    from tooling.tool_manager import MCPToolManager, Tool

    async def run():
        kb = KnowledgeBase.__new__(KnowledgeBase)
        kb.policy = kb
        rows = [{"chunk_id": str(i), "content": str(i)} for i in range(50)]
        kb.search = lambda q, n: rows[:n]
        kb._lexical = SimpleNamespace(search=lambda q, n: [])
        manager = MCPToolManager(api_key="test")
        manager.register(Tool(name="knowledge_search", handler=kb.search_handler, description="test",
                              schema={"type": "object"}))

        async def rerank(q, candidates, k, *, knowledge):
            assert knowledge and len(candidates) == RERANK_CANDIDATES and k == 5
            return candidates[-k:], True

        manager._rerank_with_status = rerank
        try:
            direct = await manager.call("knowledge_search", {"query": "test", "top_k": 5})
            assert len(direct.data) == 5
            result = await manager.search_knowledge("test", 5)
            assert result.reranked and len(result.data) == 5
            assert result.data[-1]["chunk_id"] == str(RERANK_CANDIDATES - 1)
        finally:
            await manager._client.close()

    asyncio.run(run())
