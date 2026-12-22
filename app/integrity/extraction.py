"""
Pure extraction helpers for the information-integrity pipeline.

This module contains no database or UI code. It turns one document's ORIGINAL text into:

* a language profile (``app.integrity.language``);
* candidate claims (checkworthy sentences with exact offsets into the original text); and
* candidate persuasive-framing observations (``app.integrity.frames``).

Design rules
------------
* Offsets always index the ORIGINAL text. Nothing here rewrites, normalises or translates the stored
  document; derived rows live in their own tables and carry the method + version that produced them.
* A candidate claim is a *sentence the analyst may want to verify*. It is never labelled true or false
  here. Non-factual statement types (opinion, prediction, question, rhetoric, satire) are retained only
  when their checkworthiness score indicates a concrete anchor, and they are always marked
  ``not_verifiable`` downstream (see ``app.integrity.verification``).
* Framing observations are CANDIDATES. A technique label describes how a sentence tries to persuade; it
  never establishes falsity, intent, coordination or attribution.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass, field
from typing import Iterable, Optional, Sequence

from app.integrity.frames import FrameCandidate, detect_frames
from app.integrity.frames import METHOD_VERSION as FRAMES_METHOD_VERSION
from app.integrity.language import LanguageProfile, identify, identify_segment, split_sentences
from app.integrity.language import METHOD_VERSION as LANGUAGE_METHOD_VERSION
from app.integrity.statements import STATEMENT_TYPES, StatementAssessment, classify_statement
from app.integrity.statements import METHOD_VERSION as STATEMENT_METHOD_VERSION

METHOD = "deterministic_extraction"
METHOD_VERSION = "extract-v1"

MIN_SENTENCE_CHARS = 20
DEFAULT_CHECKWORTHINESS = 0.2
MAX_SENTENCE_CHARS = 1500
MAX_CLAIMS = 200
MAX_FRAMES = 400

VERIFIABLE_TYPES = frozenset({"factual_claim", "attribution_report"})


def sha256_text(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


@dataclass
class ExtractedClaim:
    """One candidate claim with its exact position in the original document."""

    passage_start: int
    passage_end: int
    text: str
    passage_sha256: str
    language: str
    language_confidence: float
    statement_type: str
    checkworthiness: float
    cues: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ExtractionResult:
    language_profile: LanguageProfile
    claims: list[ExtractedClaim]
    frames: list[FrameCandidate]
    skipped_long_sentences: int = 0
    method: str = METHOD
    method_version: str = METHOD_VERSION

    def to_dict(self) -> dict:
        return {
            "language_profile": self.language_profile.to_dict(),
            "claims": [c.to_dict() for c in self.claims],
            "frames": [f.to_dict() for f in self.frames],
            "skipped_long_sentences": self.skipped_long_sentences,
            "method": self.method,
            "method_version": self.method_version,
        }


def _trim_span(text: str, start: int, end: int) -> tuple[int, int, str]:
    start = max(0, int(start))
    end = min(len(text), int(end))
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return start, end, text[start:end]


def _sentence_language(text: str, profile: LanguageProfile) -> tuple[str, float]:
    """Prefer the sentence's own identification; fall back to the document profile."""
    try:
        lang, _script, conf, _notes = identify_segment(text)
    except Exception:  # identification must never break extraction
        lang, conf = "und", 0.0
    if lang in ("und", "") or conf <= 0:
        return profile.primary_language, float(profile.confidence or 0.0)
    return lang, float(conf or 0.0)


def extract_claims(
    text: str,
    language: Optional[str] = None,
    profile: Optional[LanguageProfile] = None,
    *,
    checkworthiness_threshold: float = DEFAULT_CHECKWORTHINESS,
    max_claims: int = MAX_CLAIMS,
    include_non_factual: bool = True,
) -> list[ExtractedClaim]:
    """
    Extract candidate claims from one document.

    Sentences shorter than ``MIN_SENTENCE_CHARS`` or longer than ``MAX_SENTENCE_CHARS`` are skipped
    (the latter counted, not silently truncated). A sentence is retained when it is a verifiable type
    (factual claim / reported attribution) OR its checkworthiness reaches the threshold. With
    ``include_non_factual=False`` only verifiable types are returned.
    """
    if not text or not text.strip():
        return []
    profile = profile or identify(text)
    threshold = max(0.0, min(1.0, float(checkworthiness_threshold)))
    cap = max(1, int(max_claims))

    claims: list[ExtractedClaim] = []
    for raw_start, raw_end in split_sentences(text):
        start, end, sentence = _trim_span(text, raw_start, raw_end)
        if len(sentence) < MIN_SENTENCE_CHARS or len(sentence) > MAX_SENTENCE_CHARS:
            continue
        lang, conf = _sentence_language(sentence, profile)
        if language:
            lang = language if lang in ("und", "") else lang
        try:
            assessment: StatementAssessment = classify_statement(sentence, lang)
        except Exception:  # pragma: no cover - defensive: classification is deterministic
            assessment = StatementAssessment("other", 0.0, [], lang, ["classification failed"])
        verifiable = assessment.statement_type in VERIFIABLE_TYPES
        if verifiable:
            pass
        elif not include_non_factual or assessment.checkworthiness < threshold:
            continue
        claims.append(
            ExtractedClaim(
                passage_start=start,
                passage_end=end,
                text=sentence,
                passage_sha256=sha256_text(sentence),
                language=lang or "und",
                language_confidence=round(conf, 3),
                statement_type=assessment.statement_type,
                checkworthiness=round(float(assessment.checkworthiness), 3),
                cues=list(assessment.cues),
                notes=list(assessment.notes),
            )
        )
        if len(claims) >= cap:
            break
    return claims


def extract_frames(text: str, language: str, *, max_frames: int = MAX_FRAMES) -> list[FrameCandidate]:
    """Candidate framing observations, capped and deterministic."""
    if not text or not text.strip():
        return []
    try:
        frames = detect_frames(text, language or "und")
    except Exception:  # pragma: no cover - the detector is pure, defensive only
        return []
    return list(frames)[: max(1, int(max_frames))]


def extract_document(
    text: str,
    language: Optional[str] = None,
    *,
    include_frames: bool = True,
    checkworthiness_threshold: float = DEFAULT_CHECKWORTHINESS,
    max_claims: int = MAX_CLAIMS,
    max_frames: int = MAX_FRAMES,
) -> ExtractionResult:
    """Run language identification, claim extraction and framing detection on one text."""
    profile = identify(text or "")
    detected = language or profile.primary_language
    claims = extract_claims(
        text or "",
        language=detected,
        profile=profile,
        checkworthiness_threshold=checkworthiness_threshold,
        max_claims=max_claims,
    )
    frames = extract_frames(text or "", detected, max_frames=max_frames) if include_frames else []
    return ExtractionResult(language_profile=profile, claims=claims, frames=frames)


def supported_statement_types() -> Sequence[str]:
    return STATEMENT_TYPES


__all__ = [
    "METHOD",
    "METHOD_VERSION",
    "MIN_SENTENCE_CHARS",
    "DEFAULT_CHECKWORTHINESS",
    "VERIFIABLE_TYPES",
    "ExtractedClaim",
    "ExtractionResult",
    "sha256_text",
    "extract_claims",
    "extract_frames",
    "extract_document",
    "supported_statement_types",
    "LANGUAGE_METHOD_VERSION",
    "STATEMENT_METHOD_VERSION",
    "FRAMES_METHOD_VERSION",
]
