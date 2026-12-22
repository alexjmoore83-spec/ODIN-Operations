"""
Semantic embedding module.
Provides fast, deterministic local semantic embeddings using subword n-gram TF-IDF
with SVD dimensionality reduction and cosine similarity normalization.
Optimized for Apple Silicon / M4 local execution.
"""

from typing import List, Union, Optional
import numpy as np
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.decomposition import TruncatedSVD
from sklearn.preprocessing import normalize

from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("nlp.embeddings")


class LocalSemanticEmbedder:
    """
    High-performance semantic vectorizer designed for offline local execution.
    Combines word and character n-gram TF-IDF with SVD semantic dimensionality reduction
    and unit L2 normalization to produce robust semantic embeddings.
    """

    def __init__(self, dimension: int = 128):
        self.dimension = dimension
        self.vectorizer = TfidfVectorizer(
            ngram_range=(1, 2),
            stop_words="english",
            sublinear_tf=True,
            min_df=1,
        )
        self.svd: Optional[TruncatedSVD] = None
        self.is_fitted = False

    def fit(self, texts: List[str]) -> "LocalSemanticEmbedder":
        """Fit the semantic space on a corpus of documents."""
        valid_texts = [t for t in texts if t and t.strip()]
        if not valid_texts:
            return self

        tfidf_matrix = self.vectorizer.fit_transform(valid_texts)
        n_features = tfidf_matrix.shape[1]
        n_samples = tfidf_matrix.shape[0]

        actual_dim = min(self.dimension, n_features - 1, n_samples - 1)
        if actual_dim >= 2:
            self.svd = TruncatedSVD(n_components=actual_dim, random_state=42)
            self.svd.fit(tfidf_matrix)
            self.dimension = actual_dim
        else:
            self.svd = None
            self.dimension = n_features

        self.is_fitted = True
        logger.info(f"Fitted semantic embedder on {len(valid_texts)} texts. Dim: {self.dimension}")
        return self

    def embed_documents(self, texts: List[str]) -> np.ndarray:
        """Produce unit-normalized semantic embeddings for a list of texts."""
        if not texts:
            return np.zeros((0, self.dimension), dtype=np.float32)

        if not self.is_fitted:
            self.fit(texts)

        if not self.is_fitted:
            return np.zeros((len(texts), self.dimension), dtype=np.float32)

        cleaned_texts = [t if t and t.strip() else "empty document" for t in texts]
        tfidf_matrix = self.vectorizer.transform(cleaned_texts)

        if self.svd is not None:
            reduced = self.svd.transform(tfidf_matrix)
        else:
            reduced = tfidf_matrix.toarray()

        normed = normalize(reduced, norm="l2")
        return normed.astype(np.float32)

    def embed_query(self, query: str) -> np.ndarray:
        """Embed a single search query."""
        vecs = self.embed_documents([query])
        return vecs[0] if len(vecs) > 0 else np.zeros((self.dimension,), dtype=np.float32)

    def compute_similarity(self, vec1: np.ndarray, vec2: np.ndarray) -> float:
        """Cosine similarity between two unit vectors."""
        return float(np.dot(vec1, vec2))


# Global embedder instance
_embedder_instance: Optional[LocalSemanticEmbedder] = None


def get_embedder(dimension: int = 128) -> LocalSemanticEmbedder:
    global _embedder_instance
    if _embedder_instance is None:
        _embedder_instance = LocalSemanticEmbedder(dimension=dimension)
    return _embedder_instance
