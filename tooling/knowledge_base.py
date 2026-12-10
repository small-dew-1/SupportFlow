"""
RAG 知识库 —— 基于 ChromaDB 的真实检索实现。

功能：
  1. 文档导入：将文本切片后存入 ChromaDB（自动生成 Embedding）
  2. 语义检索：根据 query 从知识库中检索最相关的文档片段
  3. 与 MCP 工具框架集成：作为 knowledge_search 工具的真实 handler

ChromaDB 在这里的角色：
  - memory/ 中用于存储对话记忆（情景记忆 + 用户画像）
  - 这里用于存储知识库文档（RAG 检索）
  两者是不同的 collection，互不干扰。
"""
import asyncio
import hashlib
import json
import logging
import os
import threading
from typing import Any, Dict, List, Optional

from pathlib import Path

import chromadb
from tooling.lexical_index import LexicalIndex, fuse, RERANK_CANDIDATES

logger = logging.getLogger(__name__)


class KnowledgeBase:
    """
    基于 ChromaDB 的 RAG 知识库。

    ChromaDB 内置了 Embedding 模型（all-MiniLM-L6-v2），
    调用 add() 时自动生成向量，query() 时自动做语义匹配。
    不需要额外调用 Anthropic Embeddings API。
    """

    COLLECTION_NAME = "knowledge_base"

    def __init__(
        self,
        chroma_host: str = "localhost",
        chroma_port: int = 8000,
        chroma_path: str = "./data/chroma",
    ):
        # 优先连接独立 ChromaDB 服务；默认 embedding_function 在客户端生成向量。
        self._write_lock = threading.RLock()
        self._use_server = False
        try:
            # HttpClient 默认也会初始化 ChromaDB telemetry；显式关闭避免 posthog 兼容性错误日志。
            self._client = chromadb.HttpClient(
                host=chroma_host,
                port=chroma_port,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )
            self._client.heartbeat()
            self._use_server = True
            logger.info(f"知识库 ChromaDB 已连接: {chroma_host}:{chroma_port}")
        except Exception as ex:
            if os.getenv("ECHOMIND_ENV", "development").lower() == "production":
                raise RuntimeError("生产环境知识库 ChromaDB 不可用，禁止切换到本地库") from ex
            logger.info(f"知识库 ChromaDB 服务不可用，使用本地模式: {chroma_path}")
            self._client = chromadb.PersistentClient(
                path=chroma_path,
                settings=chromadb.Settings(anonymized_telemetry=False),
            )

        # 不传 embedding_function 时使用 ChromaDB 客户端默认模型；
        # Docker 已预下载模型，本地运行首次使用可能触发下载。
        self._collection = self._client.get_or_create_collection(
            name=self.COLLECTION_NAME,
            metadata={"description": "EchoMind RAG 知识库"},
        )

        self._retire_demo_policies()
        self._lexical = None
        # 内置的技术 FAQ 在已有卷和新卷上都可用；不会覆盖同名自定义资料。
        self._load_default_docs()

        path = os.getenv("KNOWLEDGE_FTS_PATH") or Path(chroma_path).parent / "knowledge" / "knowledge_fts.sqlite3"
        self._lexical = LexicalIndex(path)
        self._lexical.sync(self._collection)
        self.policy = self.curated_index(self._client, Path(path).with_name("retail_policy_tau2_fts.sqlite3"))

    @classmethod
    def curated_index(cls, client, lexical_path):
        """线上与离线评测共用相同的精选语料、默认向量模型及索引实现。"""
        from tooling.retail_policy import sync
        index = cls.__new__(cls)
        index._collection = client.get_or_create_collection(name="retail_policy_tau2")
        sync(index._collection)
        index._lexical = LexicalIndex(lexical_path)
        index._lexical.sync(index._collection)
        return index

    # ── 文档管理 ──────────────────────────────────────────────────────────────

    def add_documents(self, documents: List[Dict[str, str]]) -> int:
        """
        批量导入文档到知识库。

        documents 格式: [{"title": "...", "content": "..."}, ...]
        长文档会自动切片（每片 500 字）。
        """
        # 相同文档身份在同一批次只采用最后一个版本，避免重复 ID。
        prepared = {}
        for doc in documents:
            title, content = doc.get("title", ""), doc.get("content", "")
            if not isinstance(title, str) or not isinstance(content, str):
                raise ValueError("文档 title 和 content 必须是字符串")
            if not title.strip() or not content.strip():
                raise ValueError("文档标题和内容不能为空")
            explicit_id = doc.get("document_id")
            if explicit_id is not None and (not isinstance(explicit_id, str) or not explicit_id.strip()):
                raise ValueError("document_id 必须是非空字符串")
            identity = json.dumps(["explicit", explicit_id] if explicit_id else ["title", title], ensure_ascii=True)
            if not isinstance(identity, str):
                raise ValueError("document_id 必须是字符串")
            prepared[identity] = (title, content, bool(doc.get("document_id")))

        count = 0
        with self._write_lock:
            for identity, (title, content, explicit) in prepared.items():
                document_id = hashlib.sha256(identity.encode()).hexdigest()
                chunks = self._chunk_text(content, chunk_size=500)
                version = hashlib.sha256(content.encode()).hexdigest()
                ids = [f"{document_id}:{i}" for i in range(len(chunks))]
                existing = self._collection.get(where={"document_id": document_id}, include=["metadatas"])
                old_ids = set(existing["ids"])
                # 仅迁移归属可验证的旧身份；旧显式 ID 与 title: 前缀冲突时保留旧记录供核验。
                kind, value = json.loads(identity)
                legacy_identity = value if explicit else f"title:{title}"
                if not explicit or not value.startswith("title:"):
                    legacy_id = hashlib.sha256(legacy_identity.encode()).hexdigest()
                    previous = self._collection.get(where={"document_id": legacy_id}, include=["metadatas"])
                    old_ids.update(i for i, meta in zip(previous["ids"], previous["metadatas"])
                                   if (meta or {}).get("title") == title)
                if not explicit:
                    # 兼容旧版只有 title/chunk_index 元数据的片段。
                    legacy = self._collection.get(where={"title": title}, include=["metadatas"])
                    old_ids.update(i for i, meta in zip(legacy["ids"], legacy["metadatas"])
                                   if not (meta or {}).get("document_id"))
                self._collection.upsert(ids=ids, documents=chunks, metadatas=[
                    {"title": title, "document_id": document_id, "version": version,
                     "chunk_index": i, "total_chunks": len(chunks)} for i in range(len(chunks))
                ])
                stale = old_ids - set(ids)
                if stale:
                    self._collection.delete(ids=list(stale))
                count += len(chunks)
            if self._lexical is not None and prepared:
                self._lexical.sync(self._collection)
        logger.info("知识库写入 %s 个文档片段", count)
        return count

    async def add_documents_async(self, documents: List[Dict[str, str]]) -> int:
        """异步导入文档；ChromaDB 客户端为同步实现，因此放入线程池执行。"""
        return await asyncio.to_thread(self.add_documents, documents)

    def search(self, query: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """
        语义检索：根据 query 返回最相关的文档片段。

        ChromaDB 内部自动将 query 转为向量，与存储的文档向量做余弦相似度匹配。
        """
        if type(top_k) is not int or not 1 <= top_k <= RERANK_CANDIDATES:
            raise ValueError(f"候选数必须是 1–{RERANK_CANDIDATES} 的整数")
        count = self._collection.count()
        if not count:
            return []
        results = self._collection.query(
            query_texts=[query],
            n_results=min(top_k, count),
        )

        items = []
        if results["documents"] and results["documents"][0]:
            for key, doc, meta, dist in zip(
                results["ids"][0],
                results["documents"][0],
                results["metadatas"][0],
                results["distances"][0],
            ):
                items.append({
                    **{k: meta[k] for k in ("clause_id", "source_ref") if k in meta},
                    "chunk_id": key,
                    "title":    meta.get("title", ""),
                    "content":  doc,
                    "score":    round(1.0 - dist, 4),  # ChromaDB 返回距离，转为相似度
                    "chunk":    meta.get("chunk_index", 0),
                    "document_id": meta.get("document_id", ""),
                    "version": meta.get("version", ""),
                })

        return items

    async def search_async(self, query: str, top_k: int = 5, *, for_rerank: bool = False) -> List[Dict[str, Any]]:
        """异步检索；ChromaDB 客户端为同步实现，因此放入线程池执行。"""
        if type(top_k) is not int or not 1 <= top_k <= 20:
            raise ValueError("top_k 必须是 1–20 的整数")
        # 两路均从整库召回，单路故障时保留另一条路径的结果。
        limit = RERANK_CANDIDATES if for_rerank else 20
        results = await asyncio.gather(asyncio.to_thread(self.search, query, limit),
                                       asyncio.to_thread(self._lexical.search, query, limit),
                                       return_exceptions=True)
        rankings = []
        for name, result in zip(("chroma", "fts5"), results):
            if isinstance(result, Exception):
                logger.warning("知识库召回失败 %s: %s", name, type(result).__name__)
            elif isinstance(result, BaseException):
                raise result
            else:
                rankings.append(result)
        if not rankings:
            raise RuntimeError("知识库双路召回均失败")
        return fuse(rankings, limit if for_rerank else top_k)

    @property
    def doc_count(self) -> int:
        return self._collection.count()

    async def doc_count_async(self) -> int:
        """异步获取文档片段数量。"""
        return await asyncio.to_thread(self._collection.count)

    # ── MCP 工具 handler ─────────────────────────────────────────────────────

    async def search_handler(self, params: Dict[str, Any], context: Any) -> List[Dict]:
        """
        作为 MCP 工具的 handler 注册。

        MCPToolManager.register(Tool(
            name="knowledge_search",
            handler=kb.search_handler,
            ...
        ))
        """
        query = params.get("query", "")
        top_k = params.get("top_k", 5)
        index = self if (context or {}).get("knowledge_scope") == "technical" else self.policy
        return await index.search_async(query, top_k=top_k, for_rerank=(context or {}).get("for_rerank") is True)

    # ── 内部方法 ──────────────────────────────────────────────────────────────

    def _chunk_text(self, text: str, chunk_size: int = 500) -> List[str]:
        """将长文本按 chunk_size 切片，保留语义完整性（按句号/换行切分）。"""
        if len(text) <= chunk_size:
            return [text] if text.strip() else []

        chunks = []
        current = ""
        # 按句子切分
        sentences = text.replace("\n", "。").split("。")
        sentences = [sent[i:i + chunk_size] for sent in sentences
                     for i in range(0, len(sent), chunk_size)]
        for sent in sentences:
            sent = sent.strip()
            if not sent:
                continue
            if len(current) + len(sent) + 1 > chunk_size:
                if current:
                    chunks.append(current)
                current = sent
            else:
                current = f"{current}。{sent}" if current else sent

        if current:
            chunks.append(current)

        return chunks

    def _retire_demo_policies(self):
        # 精确匹配旧种子的标题和正文摘要，保留同名的用户上传资料。
        legacy_seeds = {
            "退款政策": "e4b40a68a4bd522e93e91479b81abf818e06ecc17cf217d716c4dbfe295ee3f7",
            "订单查询": "faae5da225a4662a81554146ba9b335c8d6b80220025f8e320706a2bc39a4ca0",
            "会员与积分": "ee10d33cc7b96cbec8b35b9c7a4c9f0f86a88c78cec26738c252da4abf0cb1e6",
            "配送说明": "9ddc4fc42b97b59d13710c770db288e77378dea2eb767311f6cc440ed2434678",
        }
        for title, fingerprint in legacy_seeds.items():
            rows = self._collection.get(where={"title": title}, include=["documents", "metadatas"])
            legacy_ids = [key for key, doc, meta in zip(rows["ids"], rows["documents"], rows["metadatas"])
                          if hashlib.sha256(doc.encode()).hexdigest() == fingerprint
                          and (meta or {}).get("document_id") in {None,
                              hashlib.sha256(json.dumps(["title", title], ensure_ascii=True).encode()).hexdigest(),
                              hashlib.sha256(f"title:{title}".encode()).hexdigest()}]
            if legacy_ids:
                self._collection.delete(ids=legacy_ids)

    def _load_default_docs(self) -> None:
        """导入默认知识库文档（客服场景常见问题）。"""
        from tooling.retail_policy import support_faq
        default_docs = [doc for doc in support_faq()
                        if not self._collection.get(where={"title": doc["title"]}, include=[])["ids"]]
        self.add_documents(default_docs)
        logger.info(f"已导入默认知识库: {len(default_docs)} 篇文档")
