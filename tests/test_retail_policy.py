import asyncio

from tooling.lexical_index import LexicalIndex
from tooling.retail_policy import documents, sync


class Collection:
    def __init__(self):
        self.rows = {}
        self.writes = 0

    def get(self, **kwargs):
        return {"ids": list(self.rows), "documents": [d for d, m in self.rows.values()],
                "metadatas": [m for d, m in self.rows.values()]}

    def count(self):
        return len(self.rows)

    def upsert(self, ids, documents, metadatas):
        self.rows.update(zip(ids, zip(documents, metadatas)))
        self.writes += 1

    def delete(self, ids):
        for key in ids:
            del self.rows[key]


def test_policy_citations_and_persistent_index(tmp_path):
    collection = Collection()
    collection.rows["obsolete"] = ("旧政策", {})
    sync(collection)
    sync(collection)
    assert collection.writes == 1 and set(collection.rows) == set(documents())
    index = LexicalIndex(tmp_path / "retail.db")
    index.sync(collection)
    hits = LexicalIndex(index.path).search("退货退款去向 可以退回已有礼品卡吗", 5)
    hit = next(row for row in hits if row["clause_id"] == "return.destination")
    assert "#L122-L124" in hit["source_ref"]
    assert "5至7" not in hit["content"]
    assert "5至7" in collection.rows["cancel.refund"][0]


def test_retired_content_is_isolated_from_both_retrieval_paths(tmp_path, monkeypatch):
    import chromadb
    from tooling.knowledge_base import KnowledgeBase

    # 使用真实 Chroma 与 FTS5；固定测试向量使本用例只考察索引隔离。
    class Embedding:
        def __call__(self, input):
            return [[1., 0.] for _ in input]

    client = chromadb.PersistentClient(path=str(tmp_path / "chroma"))
    class Remote:
        def heartbeat(self):
            return True
        def get_or_create_collection(self, **kwargs):
            return client.get_or_create_collection(embedding_function=Embedding(), **kwargs)
    monkeypatch.setattr(chromadb, "HttpClient", lambda **kwargs: Remote())
    monkeypatch.setenv("KNOWLEDGE_FTS_PATH", str(tmp_path / "tech.sqlite3"))
    monkeypatch.setenv("ECHOMIND_SEED_DEMO_DOCS", "false")
    kb = KnowledgeBase()
    kb.add_documents([{"title": "退款政策", "content": "上传的测试资料：所有售后免运费。"}])
    reopened = KnowledgeBase()
    assert reopened.policy.doc_count == len(documents())
    hits = asyncio.run(reopened.search_handler({"query": "退货运费"}, None))
    assert hits and all("clause_id" in hit and "rrf_score" in hit for hit in hits)
    assert all("所有售后免运费" not in hit["content"] for hit in hits)
    technical = asyncio.run(reopened.search_handler({"query": "退货运费"}, {"knowledge_scope": "technical"}))
    assert any("所有售后免运费" in hit["content"] for hit in technical)

    faq = asyncio.run(reopened.search_handler({"query": "账户安全密码重置"}, {"knowledge_scope": "technical"}))
    assert any(hit["title"] == "账户安全" for hit in faq)
    assert reopened.policy._collection.get(ids=["faq.account_security", "faq.technical_support"])["ids"]
