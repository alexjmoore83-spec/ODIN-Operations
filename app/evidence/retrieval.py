"""
Evidence Retrieval and Local RAG Indexer.
Chunks documents, embeds text using local semantic embedder,
stores in-memory vector index with metadata, and provides hybrid semantic + keyword retrieval.
"""

from typing import List, Dict, Any, Optional, Tuple
import numpy as np
import re
from sqlalchemy.orm import Session

from app.database.models import Document, Source, Evidence
from app.nlp.embeddings import get_embedder, LocalSemanticEmbedder
from app.core.logging import get_logger

logger = get_logger("evidence.retrieval")


class DocumentChunk:
    """A retrievable text chunk with rich OSINT provenance metadata."""

    def __init__(
        self,
        chunk_id: str,
        document_id: int,
        text: str,
        platform: str,
        author: str,
        url: str,
        publication_timestamp: str,
        source_name: str,
        content_hash: str,
    ):
        self.chunk_id = chunk_id
        self.document_id = document_id
        self.text = text
        self.platform = platform
        self.author = author
        self.url = url
        self.publication_timestamp = publication_timestamp
        self.source_name = source_name
        self.content_hash = content_hash


class LocalVectorIndex:
    """
    High-performance in-memory vector index with cosine similarity search and keyword filtering.
    Zero external server dependency, optimal for local Apple Silicon execution.
    """

    def __init__(self, dimension: int = 128):
        self.dimension = dimension
        self.chunks: List[DocumentChunk] = []
        self.embeddings: Optional[np.ndarray] = None
        self.embedder: LocalSemanticEmbedder = get_embedder(dimension=dimension)

    def chunk_document(self, doc: Document, chunk_size: int = 300, overlap: int = 50) -> List[DocumentChunk]:
        """Split a document into overlapping word chunks with provenance metadata."""
        from app.core.erasure import is_erased_text

        if is_erased_text(doc.text):
            return []  # erased on request: never index the tombstone
        words = doc.text.split()
        if not words:
            return []

        chunks = []
        src_name = doc.source.name if doc.source else "Direct Document"
        pub_ts = doc.publication_timestamp.isoformat() if doc.publication_timestamp else ""

        if len(words) <= chunk_size:
            chunk_id = f"DOC-{doc.id}-CH0"
            chunks.append(DocumentChunk(
                chunk_id=chunk_id,
                document_id=doc.id,
                text=doc.text,
                platform=doc.platform,
                author=doc.author,
                url=doc.url or "",
                publication_timestamp=pub_ts,
                source_name=src_name,
                content_hash=doc.content_hash,
            ))
            return chunks

        idx = 0
        chunk_num = 0
        while idx < len(words):
            chunk_words = words[idx : idx + chunk_size]
            chunk_text = " ".join(chunk_words)
            chunk_id = f"DOC-{doc.id}-CH{chunk_num}"
            chunks.append(DocumentChunk(
                chunk_id=chunk_id,
                document_id=doc.id,
                text=chunk_text,
                platform=doc.platform,
                author=doc.author,
                url=doc.url or "",
                publication_timestamp=pub_ts,
                source_name=src_name,
                content_hash=doc.content_hash,
            ))
            idx += chunk_size - overlap
            chunk_num += 1

        return chunks

    def build_from_database(self, session: Session, max_documents: Optional[int] = 2000) -> int:
        """Load and index documents from database."""
        query = session.query(Document).order_by(Document.publication_timestamp.desc())
        if max_documents:
            query = query.limit(max_documents)

        docs = query.all()
        if not docs:
            logger.info("No documents found in database to index.")
            return 0

        all_chunks: List[DocumentChunk] = []
        for doc in docs:
            chunks = self.chunk_document(doc)
            all_chunks.extend(chunks)

        self.chunks = all_chunks
        chunk_texts = [c.text for c in self.chunks]

        # Embed all chunks
        self.embeddings = self.embedder.embed_documents(chunk_texts)
        logger.info(f"Built vector index with {len(self.chunks)} chunks from {len(docs)} documents.")
        return len(self.chunks)

    def search(
        self,
        query: str,
        top_k: int = 5,
        min_score: float = 0.18,
        platform_filter: Optional[str] = None,
        author_filter: Optional[str] = None,
        keyword_filter: Optional[str] = None,
    ) -> List[Dict[str, Any]]:
        """
        Hybrid search combining semantic cosine distance and keyword matching.
        """
        if not self.chunks or self.embeddings is None or len(self.embeddings) == 0:
            return []

        query_vec = self.embedder.embed_query(query)
        if query_vec is None or np.all(query_vec == 0):
            cosine_sims = np.zeros(len(self.chunks))
        else:
            cosine_sims = np.dot(self.embeddings, query_vec)

        # Keyword boost and stopword filtering
        stopwords = {
            "what", "are", "the", "show", "from", "around", "were", "about",
            "this", "that", "with", "exist", "exists", "reports", "report",
            "confirmed", "claims", "regarding", "records", "cataloged", "anomalies",
            "been", "have", "over", "into", "under", "deliberately", "which", "there"
        }
        query_words = set(re.findall(r"\b\w{3,}\b", query.lower())) - stopwords

        results = []
        for i, chunk in enumerate(self.chunks):
            # Apply filters
            if platform_filter and chunk.platform.lower() != platform_filter.lower():
                continue
            if author_filter and chunk.author.lower() != author_filter.lower():
                continue
            if keyword_filter and keyword_filter.lower() not in chunk.text.lower():
                continue

            sim = float(cosine_sims[i])
            # Lexical overlap with substantive query terms
            chunk_words = set(re.findall(r"\b\w{3,}\b", chunk.text.lower()))
            overlap = len(query_words.intersection(chunk_words))

            # Grounding requirement: must have substantive lexical overlap (>= 2 terms
            # for multi-term queries, or >= 1 for 1-2 term queries) to prevent false-positive matching
            min_required_overlap = 2 if len(query_words) >= 3 else 1
            if overlap >= min_required_overlap:
                final_score = round(sim + min(overlap * 0.1, 0.4), 4)
                if final_score >= min_score:
                    results.append({
                        "chunk_id": chunk.chunk_id,
                        "document_id": chunk.document_id,
                        "text": chunk.text,
                        "score": final_score,
                        "semantic_similarity": round(sim, 4),
                        "lexical_overlap": overlap,
                        "platform": chunk.platform,
                        "author": chunk.author,
                        "url": chunk.url,
                        "publication_timestamp": chunk.publication_timestamp,
                        "source_name": chunk.source_name,
                        "content_hash": chunk.content_hash,
                    })

        # Sort descending by score
        results.sort(key=lambda x: x["score"], reverse=True)
        return results[:top_k]


# Global vector index singleton
_vector_index: Optional[LocalVectorIndex] = None


def get_vector_index() -> LocalVectorIndex:
    global _vector_index
    if _vector_index is None:
        _vector_index = LocalVectorIndex()
    return _vector_index
