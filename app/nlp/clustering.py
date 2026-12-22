"""
Document clustering engine.
Performs semantic clustering of document embeddings using KMeans or Agglomerative Clustering.
"""

from typing import List, Dict, Any, Tuple
import numpy as np
from sklearn.cluster import MiniBatchKMeans, AgglomerativeClustering
from sklearn.metrics import pairwise_distances_argmin_min

from app.core.logging import get_logger

logger = get_logger("nlp.clustering")


def cluster_embeddings(
    embeddings: np.ndarray,
    n_clusters: int = 5,
    method: str = "kmeans",
) -> Tuple[np.ndarray, List[int]]:
    """
    Cluster embeddings into n_clusters.
    Returns:
        labels: array of cluster assignments (one per document)
        exemplar_indices: index of the document closest to each cluster center
    """
    n_samples = len(embeddings)
    if n_samples == 0:
        return np.array([]), []

    actual_k = min(n_clusters, n_samples)
    if actual_k <= 1:
        return np.zeros(n_samples, dtype=int), [0]

    if method == "agglomerative" and n_samples < 2000:
        model = AgglomerativeClustering(n_clusters=actual_k, metric="cosine", linkage="average")
        labels = model.fit_predict(embeddings)
        # Find medoid for each cluster
        exemplars = []
        for c in range(actual_k):
            members = np.where(labels == c)[0]
            if len(members) == 0:
                exemplars.append(0)
                continue
            centroid = embeddings[members].mean(axis=0, keepdims=True)
            closest, _ = pairwise_distances_argmin_min(centroid, embeddings[members])
            exemplars.append(int(members[closest[0]]))
        return labels, exemplars
    else:
        # MiniBatchKMeans is extremely fast and scalable for thousands of documents
        kmeans = MiniBatchKMeans(n_clusters=actual_k, random_state=42, batch_size=256, n_init="auto")
        labels = kmeans.fit_predict(embeddings)
        closest, _ = pairwise_distances_argmin_min(kmeans.cluster_centers_, embeddings)
        exemplars = [int(idx) for idx in closest]
        return labels, exemplars
