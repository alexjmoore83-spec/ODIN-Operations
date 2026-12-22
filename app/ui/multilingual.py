"""
Multilingual content panel (shared by Evidence, Collection and Workspace).

Display modes ORIGINAL | TRANSLATION | SIDE-BY-SIDE with Unicode and right-to-left support for
Arabic, Persian and Dari. The original text is always preserved and authoritative; translations are
labelled as machine-generated (computed) and never as human-verified.

Security: every dynamic value (text, language code, provider/model, status, error message, hashes)
is HTML-escaped before being placed in markup.
"""

from typing import Optional

import streamlit as st

from app.database.models import Document, DocumentTranslation
from app.ui.components import clean_html, esc, status_badge_html

LANGUAGE_DISPLAY_NAMES = {
    "ru": "Russian (ru)",
    "zh": "Simplified Chinese (zh)",
    "ar": "Arabic (ar)",
    "fa": "Persian / Farsi (fa)",
    "prs": "Dari (prs)",
    "fa/prs": "Persian-script / Dari-Persian undifferentiated (fa/prs)",
    "tr": "Turkish (tr)",
    "en": "English (en)",
    "unknown": "Unknown Language",
}

RTL_LANGUAGES = {"ar", "fa", "prs", "fa/prs"}

_MT_LABEL = "Machine translation · not human-verified"
_TEXT_BOX = (
    "font-size: 0.86rem; color: var(--text-primary); line-height: 1.5; background: var(--bg-sunken); "
    "padding: 8px 12px; border-radius: var(--radius-sm); border: 1px solid var(--border-subtle); white-space: pre-wrap;"
)
_PANEL = (
    "background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: var(--radius-sm); "
    "padding: 10px; margin-top: 6px;"
)


def is_multilingual_document(doc: Document) -> bool:
    """Check if document is non-English or has translation records."""
    if not doc:
        return False
    if doc.language and doc.language != "en":
        return True
    if hasattr(doc, "translations") and doc.translations:
        return True
    return False


def _hash_prefix(value: Optional[str]) -> str:
    return esc(str(value)[:12]) + "…" if value else "n/a"


def _translation_ok(trans: Optional[DocumentTranslation]) -> bool:
    return bool(trans and trans.translation_status == "TRANSLATED" and trans.translated_text)


def _original_html(text: str, lang_name: str, direction: str, align: str, compact: bool = False) -> str:
    return clean_html(f"""
    <div style="{_PANEL}{' height: 100%;' if compact else ''}">
        <div style="display:flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; font-size: 0.72rem;">
            <span>{status_badge_html('observed', 'Original · authoritative')}
                <span style="color: var(--accent-cyan); font-weight: 700; margin-left: 6px;">{esc(lang_name)}</span></span>
            <span class="mono" style="color: var(--text-dim);">DIRECTION {esc(direction.upper())}</span>
        </div>
        <div dir="{esc(direction)}" style="text-align: {esc(align)}; {_TEXT_BOX}{' min-height: 120px;' if compact else ''}">{esc(text)}</div>
    </div>
    """)


def _translation_html(trans: DocumentTranslation, compact: bool = False) -> str:
    provider = esc(trans.translation_provider or "unknown")
    model = esc(trans.translation_model or "n/a")
    return clean_html(f"""
    <div style="{_PANEL}{' height: 100%;' if compact else ''}">
        <div style="display:flex; justify-content: space-between; align-items: center; gap: 6px; flex-wrap: wrap; margin-bottom: 6px; font-size: 0.72rem;">
            <span>{status_badge_html('computed', _MT_LABEL)}</span>
            <span class="mono" style="color: var(--text-dim);">{esc(trans.source_language or '?')} → {esc(trans.target_language or 'en')} · {esc(trans.translation_status)}</span>
        </div>
        <div dir="ltr" style="text-align: left; {_TEXT_BOX}{' min-height: 120px;' if compact else ''}">{esc(trans.translated_text)}</div>
        <div class="telemetry-box" style="margin-top: 6px;">
            <div style="display:flex; gap: 14px; flex-wrap: wrap; font-size: 0.70rem;">
                <span>PROVIDER <strong style="color: var(--text-secondary);">{provider}</strong></span>
                <span>MODEL <span style="color: var(--text-muted);">{model}</span></span>
                <span>ORIGINAL HASH <code>{_hash_prefix(trans.original_text_hash)}</code></span>
                <span>TRANSLATED HASH <code>{_hash_prefix(trans.translated_text_hash)}</code></span>
            </div>
        </div>
    </div>
    """)


def _unavailable_html(trans: Optional[DocumentTranslation], lang_name: str, compact: bool = False) -> str:
    status_text = trans.translation_status if trans else "TRANSLATION_UNAVAILABLE"
    err = (trans.error_message or "") if trans else ""
    err_html = f'<div style="font-size: 0.74rem; color: var(--text-muted); margin-top: 4px;">{esc(err)}</div>' if err else ""
    return clean_html(f"""
    <div style="{_PANEL} border-left: 3px solid var(--accent-amber);{' height: 100%;' if compact else ''}">
        <div>{status_badge_html('not_established', str(status_text).replace('_', ' '))}</div>
        {err_html}
        <div style="font-size: 0.74rem; color: var(--text-dim); margin-top: 4px;">
            No machine translation is available. The original text in {esc(lang_name)} is preserved and remains authoritative.
        </div>
    </div>
    """)


def render_multilingual_content_view(
    doc: Document,
    excerpt: Optional[str] = None,
    key_prefix: str = "ml",
) -> bool:
    """
    Renders an in-place display mode toggle:
    ORIGINAL | TRANSLATION | SIDE-BY-SIDE
    Returns True if rendered, False if doc is standard English.
    """
    if not is_multilingual_document(doc):
        return False

    src_lang = doc.language or "unknown"
    lang_name = LANGUAGE_DISPLAY_NAMES.get(src_lang, str(src_lang).upper())
    is_rtl = src_lang in RTL_LANGUAGES
    direction = "rtl" if is_rtl else "ltr"
    align = "right" if is_rtl else "left"

    trans: Optional[DocumentTranslation] = doc.get_translation("en")
    orig_text = excerpt or doc.text or ""

    view_mode = st.radio(
        "Display Mode:",
        options=["ORIGINAL", "TRANSLATION", "SIDE-BY-SIDE"],
        index=0,
        horizontal=True,
        key=f"{key_prefix}_view_mode_{doc.id}",
        label_visibility="collapsed",
    )

    if view_mode == "ORIGINAL":
        st.markdown(_original_html(orig_text, lang_name, direction, align), unsafe_allow_html=True)
    elif view_mode == "TRANSLATION":
        if _translation_ok(trans):
            st.markdown(_translation_html(trans), unsafe_allow_html=True)
            if excerpt:
                st.caption("The translation covers the full document; the original panel shows only the cited excerpt.")
        else:
            st.markdown(_unavailable_html(trans, lang_name), unsafe_allow_html=True)
    else:
        col1, col2 = st.columns(2)
        with col1:
            st.markdown(_original_html(orig_text, lang_name, direction, align, compact=True), unsafe_allow_html=True)
        with col2:
            if _translation_ok(trans):
                st.markdown(_translation_html(trans, compact=True), unsafe_allow_html=True)
            else:
                st.markdown(_unavailable_html(trans, lang_name, compact=True), unsafe_allow_html=True)

    return True
