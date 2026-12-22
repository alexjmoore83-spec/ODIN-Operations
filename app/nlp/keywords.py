"""
Keyword and keyphrase extraction module.
Uses TF-IDF scoring and n-gram co-occurrence to extract representative keywords and topics.
"""

from typing import List, Tuple
from collections import Counter
import re
from sklearn.feature_extraction.text import TfidfVectorizer

STOPWORDS = {
    "the", "a", "an", "and", "or", "but", "in", "on", "at", "to", "for", "with",
    "by", "about", "against", "between", "into", "through", "during", "before",
    "after", "above", "below", "from", "up", "down", "in", "out", "on", "off",
    "over", "under", "again", "further", "then", "once", "here", "there", "when",
    "where", "why", "how", "all", "any", "both", "each", "few", "more", "most",
    "other", "some", "such", "no", "nor", "not", "only", "own", "same", "so",
    "than", "too", "very", "s", "t", "can", "will", "just", "don", "should", "now",
    "is", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do",
    "does", "did", "this", "that", "these", "those", "it", "its", "they", "them",
    "their", "we", "us", "our", "you", "your", "he", "him", "his", "she", "her",
    "said", "reported", "source", "post", "news", "https", "http", "com", "org",
    "net", "synth", "rss", "feed", "xml", "json", "item", "html",
    # Publisher and wire agency names to prevent publisher attribution dominating narrative themes
    "reuters", "bloomberg", "ap", "afp", "scmp", "wsj", "nyt", "ft", "times",
    "press", "daily", "herald", "tribune", "gazette", "chronicle", "imd", "nikkei",
}

# Regex to strip synthetic/demo fixture markers prior to n-gram extraction
SYNTHETIC_MARKER_REGEX = re.compile(
    r"\[(?:SYNTHETIC|DEMO)[^\]]*\]",
    re.IGNORECASE,
)

# Regex to strip trailing news publisher attribution (e.g., ' - Reuters', ' | Bloomberg')
PUBLISHER_SUFFIX_REGEX = re.compile(
    r"\s+[-|]\s+[A-Za-z0-9\s\.\&\,\'\(\)\/]{2,40}$",
    re.IGNORECASE,
)


def strip_publisher_attribution(text: str) -> str:
    """Strip trailing publisher attributions from news headlines (e.g. ' - Reuters', ' - Bloomberg')."""
    if not text:
        return ""
    return PUBLISHER_SUFFIX_REGEX.sub("", text).strip()


def clean_text_for_nlp(text: str) -> str:
    """Strip benchmark transparency markers and publisher attribution suffixes prior to NLP extraction."""
    if not text:
        return ""
    cleaned = SYNTHETIC_MARKER_REGEX.sub("", text)
    cleaned = PUBLISHER_SUFFIX_REGEX.sub("", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def extract_keywords_tfidf(texts: List[str], top_k: int = 10, ngram_range: Tuple[int, int] = (1, 2)) -> List[Tuple[str, float]]:
    """Extract top keywords and keyphrases across a corpus using TF-IDF."""
    if not texts:
        return []

    valid_texts = [clean_text_for_nlp(t) for t in texts if isinstance(t, str) and len(t.strip()) > 5]
    valid_texts = [t for t in valid_texts if len(t) > 3]
    if not valid_texts:
        return []

    try:
        vectorizer = TfidfVectorizer(
            ngram_range=ngram_range,
            stop_words=list(STOPWORDS),
            max_features=200,
            sublinear_tf=True,
        )
        tfidf_matrix = vectorizer.fit_transform(valid_texts)
        feature_names = vectorizer.get_feature_names_out()
        scores = tfidf_matrix.sum(axis=0).A1
        keyword_scores = list(zip(feature_names, scores))
        keyword_scores.sort(key=lambda x: x[1], reverse=True)
        return [(k, round(float(s), 3)) for k, s in keyword_scores[:top_k]]
    except Exception:
        # Fallback word frequency
        words = []
        for t in valid_texts:
            tokens = re.findall(r"\b[a-zA-Z]{3,}\b", t.lower())
            words.extend([w for w in tokens if w not in STOPWORDS])
        counts = Counter(words).most_common(top_k)
        return [(k, float(v)) for k, v in counts]


def extract_document_keywords(text: str, top_k: int = 5) -> List[str]:
    """Extract key terms from a single document."""
    cleaned = clean_text_for_nlp(text)
    tokens = re.findall(r"\b[a-zA-Z]{3,}\b", cleaned.lower())
    filtered = [w for w in tokens if w not in STOPWORDS]
    counts = Counter(filtered).most_common(top_k)
    return [k for k, _ in counts]
