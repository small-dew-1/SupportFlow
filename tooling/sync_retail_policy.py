"""在与 API 相同的存储配置下同步官方零售政策。"""
import os

from tooling.knowledge_base import KnowledgeBase


if __name__ == "__main__":
    kb = KnowledgeBase(chroma_host=os.getenv("CHROMA_HOST", "chromadb"),
                       chroma_port=int(os.getenv("CHROMA_PORT", "8000")),
                       chroma_path=os.getenv("CHROMA_PERSIST_DIRECTORY", "/app/data/chroma"))
    print(f"零售政策与客服 FAQ 已同步，共 {kb.policy.doc_count} 条。")

