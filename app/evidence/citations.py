"""
Evidence Citation formatting and audit verification.
Validates that AI and analyst statements reference existing, verifiable EVID tokens.
"""

import re
from typing import List, Dict, Any, Tuple, Optional
from sqlalchemy.orm import Session
from app.database.models import Evidence

# EVID tokens are zero-padded to at least six digits; IDs beyond 999999 keep growing.
CITATION_REGEX = re.compile(r"\b(EVID-\d{6,})\b")
# Unregistered catalog document references produced by the AI context builder. They are
# never evidence: the firewall reports them but never counts them as valid citations.
DOC_REFERENCE_REGEX = re.compile(r"\b(DOC-\d+)\b")
# Anything that *looks like* an evidence citation (any case, any separator, any digit count).
# Non-canonical matches are malformed citations: rejected and neutralized, never silently ignored.
LOOKALIKE_CITATION_REGEX = re.compile(r"(?<![A-Za-z0-9])(?:E\s*V\s*I\s*D)[\s_:\-\u2010-\u2015#]*\d{1,12}(?!\d)", re.IGNORECASE)


def _as_text(text: Any) -> str:
    """Coerce arbitrary model/provider output to text (None -> '')."""
    if text is None:
        return ""
    if isinstance(text, bytes):
        return text.decode("utf-8", errors="replace")
    return text if isinstance(text, str) else str(text)


def extract_malformed_citations(text: Any) -> List[str]:
    """Citation look-alikes that are not canonical ``EVID-dddddd`` tokens (e.g. 'evid-123456', 'EVID 123456', 'EVID-12345')."""
    t = _as_text(text)
    out = []
    for m in LOOKALIKE_CITATION_REGEX.finditer(t):
        s = m.group(0)
        if not CITATION_REGEX.fullmatch(s):
            out.append(s)
    return list(dict.fromkeys(out))

_TAXONOMY_NAMES = ("OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED")
_HEADER_REGEX = re.compile(
    r"^\s*[#>*_\s]*(?:\d+[.)]\s*)?[*_]*\s*"
    r"(?P<name>OBSERVED|COMPUTED|INTERPRETED|NOT ESTABLISHED|Observed|Computed|Interpreted|Not Established)\b"
    r"(?P<rest>.*)$"
)
_HEADER_REST_UPPER = re.compile(r"^\s*(?:\([^)]*\))?\s*[*_]*\s*(?:[:\-\u2014]|$)")
_HEADER_REST_TITLE = re.compile(r"^\s*(?:\([^)]*\))?\s*[*_]*\s*(?::|$)")
_BULLET_REGEX = re.compile(r"^\s*(?:[-*\u2022+]|\d+[.)])\s+(?P<body>.*)$")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z\[\"'(])")
# Statements that assert the *absence* of evidence are not factual claims needing a citation.
_ABSENCE_REGEX = re.compile(
    r"\bno\b(?:\s+\w+){0,3}?\s+(?:evidence|records?)\b|\bnot\s+available\b|\bnot\s+established\b"
    r"|\binsufficient\b|^\s*none\.?\s*$",
    re.IGNORECASE,
)


def extract_unregistered_references(text: str) -> List[str]:
    """Extract DOC-n unregistered context references (deduplicated, in order)."""
    if not text:
        return []
    return list(dict.fromkeys(DOC_REFERENCE_REGEX.findall(text)))


def _parse_header(line: str) -> Optional[Tuple[str, str]]:
    """Return (SECTION NAME, inline remainder) if ``line`` is a taxonomy section header."""
    m = _HEADER_REGEX.match(line)
    if not m:
        return None
    name, rest = m.group("name"), m.group("rest")
    pattern = _HEADER_REST_UPPER if name.isupper() else _HEADER_REST_TITLE
    if not pattern.match(rest):
        return None
    inline = re.sub(r"^\s*(?:\([^)]*\))?\s*[*_]*\s*[:\-\u2014]?\s*[*_]*\s*", "", rest).strip()
    return name.upper(), inline


def find_uncited_observed_statements(text: str, valid_tokens: Any) -> Tuple[bool, List[str]]:
    """
    Locate the OBSERVED section of a synthesis and return statements that carry no valid citation.

    Units: each bullet (with its continuation lines) is one statement; non-bullet prose is split
    into sentences. Statements asserting the absence of evidence ("No primary evidence records
    are available") are exempt. Statements are flagged, never removed.

    Returns ``(observed_section_found, uncited_statements)``.
    """
    if not text:
        return False, []
    valid = set(valid_tokens or [])

    section_lines: List[str] = []
    found = False
    in_observed = False
    for raw_line in text.splitlines():
        header = _parse_header(raw_line)
        if header:
            name, inline = header
            in_observed = name == "OBSERVED"
            if in_observed:
                found = True
                if inline:
                    section_lines.append(inline)
            continue
        if in_observed:
            section_lines.append(raw_line)

    statements: List[str] = []
    current: Optional[str] = None
    for line in section_lines:
        stripped = line.strip()
        if not stripped or set(stripped) <= set("-*_=#>"):
            if current:
                statements.append(current)
                current = None
            continue
        bullet = _BULLET_REGEX.match(line)
        if bullet:
            if current:
                statements.append(current)
            current = bullet.group("body").strip()
        elif current is not None and line[:1].isspace():
            current = f"{current} {stripped}"
        else:
            if current:
                statements.append(current)
                current = None
            statements.extend(s.strip() for s in _SENTENCE_SPLIT.split(stripped) if s.strip())
    if current:
        statements.append(current)

    uncited = []
    for stmt in statements:
        plain = stmt.strip(" *_")
        if not plain or _ABSENCE_REGEX.search(plain):
            continue
        if any(tok in valid for tok in extract_citations(plain)):
            continue
        uncited.append(plain)
    return found, uncited


def extract_citations(text: str) -> List[str]:
    """Extract all EVID-xxxxxx citations found in text."""
    text = _as_text(text)
    if not text:
        return []
    matches = CITATION_REGEX.findall(text)
    # Deduplicate while preserving order
    seen = set()
    result = []
    for m in matches:
        if m not in seen:
            seen.add(m)
            result.append(m)
    return result


def validate_citations(
    session: Session,
    text: str,
    authorized_tokens: Optional[Any] = None,
    investigation_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Verify citations in a text against the database registry and authorized tokens.
    
    If authorized_tokens is provided, a citation is valid ONLY if:
    1. It is present in authorized_tokens (was actually supplied in the query context)
    2. It exists in the database Evidence registry
    
    If investigation_id is provided, a citation is additionally valid ONLY if the Evidence
    record is attached to that investigation or is unassigned catalog evidence. Tokens
    attached to a *different* investigation are rejected and reported in
    ``cross_investigation_citations`` (prevents cross-case contamination).
    
    Tokens in the database but NOT in authorized_tokens are rejected as unauthorized.
    Tokens not in the database are rejected as invented/unverified.
    Non-canonical look-alikes ('evid-123456', 'EVID 123456', 'EVID-12345') are rejected as
    ``malformed_citations`` (and included in ``invalid_citations`` so they get neutralized).
    Non-string input is coerced to text instead of raising.
    """
    text = _as_text(text)
    extracted = extract_citations(text)
    malformed = extract_malformed_citations(text)
    if not extracted:
        return {
            "has_citations": bool(malformed),
            "is_fully_sourced": False,
            "valid_citations": [],
            "invalid_citations": list(malformed),
            "unverified_citations": list(malformed),
            "unauthorized_citations": [],
            "invented_citations": [],
            "cross_investigation_citations": [],
            "malformed_citations": malformed,
            "total_citations_found": len(malformed),
        }

    auth_set = set(authorized_tokens) if authorized_tokens is not None else None

    valid = []
    invalid = []
    unauthorized = []
    invented = []
    cross_case = []

    records = {
        ev.evidence_id: ev
        for ev in session.query(Evidence).filter(Evidence.evidence_id.in_(extracted)).all()
    }

    for cid in extracted:
        ev_rec = records.get(cid)
        exists_in_db = ev_rec is not None

        if (
            exists_in_db
            and investigation_id is not None
            and ev_rec.investigation_id is not None
            and ev_rec.investigation_id != investigation_id
        ):
            invalid.append(cid)
            unauthorized.append(cid)
            cross_case.append(cid)
            continue

        if auth_set is not None:
            # Strict authorization check
            if cid in auth_set:
                if exists_in_db:
                    valid.append(cid)
                else:
                    invalid.append(cid)
                    invented.append(cid)
            else:
                # Token was NOT authorized for this inquiry
                invalid.append(cid)
                if exists_in_db:
                    unauthorized.append(cid)
                else:
                    invented.append(cid)
        else:
            # Fallback: legacy DB-only check
            if exists_in_db:
                valid.append(cid)
            else:
                invalid.append(cid)
                invented.append(cid)

    invalid.extend(m for m in malformed if m not in invalid)
    return {
        "has_citations": True,
        "is_fully_sourced": len(invalid) == 0,
        "valid_citations": valid,
        "invalid_citations": invalid,
        "unverified_citations": invalid,
        "unauthorized_citations": unauthorized,
        "invented_citations": invented,
        "cross_investigation_citations": cross_case,
        "malformed_citations": malformed,
        "total_citations_found": len(extracted) + len(malformed),
    }


def sanitize_citations(text: str, invalid_tokens: List[str]) -> Tuple[str, bool]:
    """
    Sanitize and neutralize unsupported or unauthorized EVID tokens in model text.
    Replaces all instances of invalid tokens with [UNSUPPORTED REFERENCE EXCLUDED]
    and prepends an explicit analytical warning banner.
    Never substitutes guessed evidence for an invalid citation.
    """
    text = _as_text(text)
    if not invalid_tokens or not text:
        return text, False

    sanitized = text
    # Neutralize both bracketed and bare tokens (longest first so look-alikes don't partially match)
    for token in sorted(set(invalid_tokens), key=len, reverse=True):
        esc_tok = re.escape(token)
        # Replace bracketed: [EVID-xxxxxx]
        sanitized = re.sub(rf"\[\s*{esc_tok}\s*\]", "[UNSUPPORTED REFERENCE EXCLUDED]", sanitized)
        # Replace bare tokens that remain (no \b: look-alikes may start/end with non-word chars)
        sanitized = re.sub(rf"(?<![A-Za-z0-9]){esc_tok}(?![0-9])", "[UNSUPPORTED REFERENCE EXCLUDED]", sanitized)

    warning_banner = (
        "> ⚠️ **CITATION INTEGRITY NOTICE:** The model generated unsupported evidence references. "
        "Those references were excluded from the analysis.\n\n"
    )

    if "CITATION INTEGRITY NOTICE" not in sanitized:
        sanitized = warning_banner + sanitized

    return sanitized, True


def audit_synthesis_citations(
    session: Session,
    text: str,
    authorized_tokens: Optional[Any] = None,
    investigation_id: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Single entry point for auditing model/analyst synthesis before display or storage.

    1. ``validate_citations`` with BOTH the tokens actually supplied in context and the investigation.
    2. Neutralises invalid tokens via ``sanitize_citations``.
    3. Flags OBSERVED statements lacking a valid citation (on the sanitised text).

    Returns every ``validate_citations`` key plus:
      sanitized_text (str), was_sanitized (bool), authorized_tokens (sorted list or None),
      investigation_id, observed_section_found (bool), uncited_observed_statements (list[str]),
      observed_fully_cited (bool), unregistered_references (list[str] of DOC-n labels).
    """
    audit = validate_citations(
        session, text, authorized_tokens=authorized_tokens, investigation_id=investigation_id
    )
    sanitized, was_sanitized = sanitize_citations(text, audit.get("invalid_citations", []))
    observed_found, uncited = find_uncited_observed_statements(sanitized, audit.get("valid_citations", []))
    audit.update({
        "sanitized_text": sanitized,
        "was_sanitized": was_sanitized,
        "authorized_tokens": sorted(set(authorized_tokens)) if authorized_tokens is not None else None,
        "investigation_id": investigation_id,
        "observed_section_found": observed_found,
        "uncited_observed_statements": uncited,
        "observed_fully_cited": observed_found and not uncited,
        "unregistered_references": extract_unregistered_references(sanitized),
    })
    return audit


def format_citation_markdown(evidence_id: str, source_name: str, date_str: str) -> str:
    """Format an evidence citation as a clickable markdown tag."""
    return f"[{evidence_id}] *(Source: {source_name} | {date_str})*"

