"""仅索引知识库切片。SQLite 事务使重建失败时仍保留上一份完整索引。"""
import hashlib
import json
import logging
import re
import sqlite3
from contextlib import closing
from pathlib import Path

logger = logging.getLogger(__name__)

# 单次重排最多读取 25 条；小库可覆盖全部，大库仍有固定上下文上限。
RERANK_CANDIDATES = 25


def tokens(text):
    """中文使用相邻双字，英文和错误码按完整词匹配。"""
    words = []
    for term in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]+", text.casefold()):
        if term.isascii() or len(term) == 1:
            words.append(term)
        else:
            words.extend(term[i:i + 2] for i in range(len(term) - 1))
    return words


class LexicalIndex:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def sync(self, collection):
        """按切片指纹增量更新。相同内容跨进程启动直接复用已有 FTS 行。"""
        with closing(sqlite3.connect(self.path, timeout=30)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS chunks (id TEXT PRIMARY KEY, fingerprint TEXT, payload TEXT)")
            db.execute("CREATE VIRTUAL TABLE IF NOT EXISTS ft USING fts5(title, body)")
            old = dict(db.execute("SELECT id, fingerprint FROM chunks"))
            changed = 0
            for offset in range(0, collection.count(), 256):
                page = collection.get(limit=256, offset=offset, include=["documents", "metadatas"])
                for key, doc, meta in zip(page["ids"], page["documents"], page["metadatas"]):
                    meta = meta or {}
                    item = dict(chunk_id=key, title=meta.get("title", ""), content=doc, score=None,
                                chunk=meta.get("chunk_index", 0), document_id=meta.get("document_id", ""),
                                version=meta.get("version", ""))
                    item.update({k: meta[k] for k in ("clause_id", "source_ref") if k in meta})
                    payload = json.dumps(item, ensure_ascii=False)
                    fingerprint = hashlib.sha256(("bigram-v1:" + payload).encode()).hexdigest()
                    if old.pop(key, None) == fingerprint:
                        continue
                    db.execute("INSERT INTO chunks VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET "
                               "fingerprint=excluded.fingerprint,payload=excluded.payload", (key, fingerprint, payload))
                    rowid, = db.execute("SELECT rowid FROM chunks WHERE id=?", (key,)).fetchone()
                    db.execute("INSERT OR REPLACE INTO ft(rowid,title,body) VALUES(?,?,?)",
                               (rowid, " ".join(tokens(item["title"])), " ".join(tokens(doc))))
                    changed += 1
            for key in old:
                db.execute("DELETE FROM ft WHERE rowid=(SELECT rowid FROM chunks WHERE id=?)", (key,))
                db.execute("DELETE FROM chunks WHERE id=?", (key,))
        logger.info("FTS5 索引同步完成，更新 %d，移除 %d", changed, len(old))

    def search(self, query, limit):
        terms = dict.fromkeys(tokens(query))
        if not terms:
            return []
        expression = " OR ".join(f'"{term}"' for term in terms)
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT c.payload FROM ft JOIN chunks c ON c.rowid=ft.rowid "
                              "WHERE ft MATCH ? ORDER BY bm25(ft, 2, 1), c.id LIMIT ?", (expression, limit))
            return [json.loads(payload) for payload, in rows]


def fuse(rankings, limit):
    """以 Chroma 切片 ID 合并两路排名。各路从第 1 名开始计分。"""
    items, scores = {}, {}
    for ranking in rankings:
        for rank, item in enumerate(ranking, 1):
            key = item["chunk_id"]
            items.setdefault(key, item)
            scores[key] = scores.get(key, 0) + 1 / (60 + rank)
    ordered = sorted(items, key=lambda key: (-scores[key], key))
    return [dict(items[key], rrf_score=round(scores[key], 8)) for key in ordered[:limit]]

