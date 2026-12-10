"""从固定版本的官方政策构建可追溯的双语条款。无需运行时下载。"""
import hashlib
import json
from pathlib import Path

DIRECTORY = Path(__file__).resolve().parents[1] / "knowledge" / "retail"


def support_faq():
    return json.loads((DIRECTORY.parent / "support_faq.json").read_text(encoding="utf8"))


def documents():
    manifest = json.loads((DIRECTORY / "manifest.json").read_text(encoding="utf8"))
    source = (DIRECTORY / "policy.md").read_bytes().replace(b"\r\n", b"\n")
    if hashlib.sha256(source).hexdigest() != manifest["sha256"]:
        raise ValueError("官方零售政策哈希不匹配")
    lines = source.decode().splitlines()
    result = {}
    for record in (DIRECTORY / "clauses.jsonl").read_text(encoding="utf8").splitlines():
        item = json.loads(record)
        start, end = item["lines"]
        key = item["clause_id"]
        if key in result or not 1 <= start <= end <= len(lines):
            raise ValueError("政策条款编号或来源行无效")
        english = "\n".join(lines[start - 1:end])
        text = item["text_zh"] + "\n" + english
        meta = dict(title=item["title"], document_id=key, clause_id=key, version=manifest["commit"],
                    source_ref=f'{manifest["source"]}/blob/{manifest["commit"]}/{manifest["path"]}#L{start}-L{end}',
                    fingerprint=hashlib.sha256((item["title"] + text).encode()).hexdigest())
        result[key] = (text, meta)
    # FAQ 参与默认召回，引用标明项目资料，避免被解释成官方政策。
    for doc in support_faq():
        key, text = doc["clause_id"], doc["content"]
        fingerprint = hashlib.sha256((doc["title"] + text).encode()).hexdigest()
        result[key] = (text, dict(title=doc["title"], document_id=key, clause_id=key,
                                  version=fingerprint, source_ref="knowledge/support_faq.json",
                                  fingerprint=fingerprint))
    return result


def sync(collection):
    """只同步专用政策集合，普通上传资料与记忆不参与替换。"""
    desired = documents()
    old = collection.get(include=["metadatas"])
    existing = dict(zip(old["ids"], old["metadatas"]))
    changed = [k for k, (_, meta) in desired.items() if meta != existing.get(k)]
    if changed:
        collection.upsert(ids=changed, documents=[desired[k][0] for k in changed],
                          metadatas=[desired[k][1] for k in changed])
    stale = existing.keys() - desired.keys()
    if stale:
        collection.delete(ids=list(stale))

