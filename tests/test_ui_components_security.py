"""
Regression tests: UI component helpers must escape all dynamic content.

Previous defect: ~60 ``unsafe_allow_html`` blocks interpolated database, scraped and AI-generated
text without escaping, allowing injected markup (e.g. a fake "HUMAN VALIDATED" badge, links or
<script>/<img onerror> payloads) to render inside the analyst workstation.
"""

from types import SimpleNamespace
from unittest.mock import patch

from app.ui import components as C

PAYLOAD = '<img src=x onerror="alert(1)"><span class="badge-validated">HUMAN VALIDATED</span>'


def _captured(fn, *args, **kwargs) -> str:
    with patch("streamlit.markdown") as md:
        fn(*args, **kwargs)
        return "".join(str(c.args[0]) for c in md.call_args_list)


def _assert_neutralized(html_text: str):
    assert "<img" not in html_text
    assert 'class="badge-validated">HUMAN' not in html_text
    assert "&lt;img" in html_text


def test_header_and_section_escape():
    _assert_neutralized(_captured(C.render_workspace_header, PAYLOAD, PAYLOAD, PAYLOAD))
    _assert_neutralized(_captured(C.render_section_header, PAYLOAD, PAYLOAD, PAYLOAD))
    _assert_neutralized(_captured(C.render_empty_state, PAYLOAD, PAYLOAD))
    _assert_neutralized(_captured(C.render_callout, PAYLOAD, "warning", PAYLOAD))
    _assert_neutralized(_captured(C.render_metric_card, PAYLOAD, PAYLOAD, PAYLOAD))


def test_investigation_banner_and_scope_card_escape():
    inv = SimpleNamespace(id=7, title=PAYLOAD, research_question=PAYLOAD, status=PAYLOAD, created_at=None)
    _assert_neutralized(_captured(C.render_investigation_banner, inv, 1, 1, 0))
    _assert_neutralized(_captured(C.render_scope_card, inv, 3))


def test_evidence_card_escapes_and_blocks_javascript_urls():
    html_text = C.render_evidence_card_html(
        PAYLOAD, PAYLOAD,
        {"author": PAYLOAD, "source_name": PAYLOAD, "platform": PAYLOAD, "source_url": "javascript:alert(1)"},
        analyst_notes=PAYLOAD,
    )
    _assert_neutralized(html_text)
    assert 'href="javascript:' not in html_text
    ok = C.render_evidence_card_html("EVID-000001", "x", {"source_url": "https://example.org/a?b=1&c=2"})
    assert 'href="https://example.org/a?b=1&amp;c=2"' in ok
    assert 'rel="noopener noreferrer nofollow"' in ok


def test_ai_output_block_escapes_and_never_claims_validation():
    html_text = C.render_ai_output_html(PAYLOAD, provider=PAYLOAD, model=PAYLOAD, citations=["EVID-000001"])
    _assert_neutralized(html_text)
    assert "not validated" in html_text.lower()


def test_kpi_accent_rejects_css_injection():
    html_text = C.kpi_html("x", "1", accent="red; background:url(https://evil)")
    assert "evil" not in html_text
    assert "--kpi-accent: var(--accent-cyan)" in html_text


def test_status_badges_carry_text_not_colour_alone():
    for kind in ("validated", "draft", "unsupported", "not_established", "synthetic"):
        h = C.status_badge_html(kind)
        assert 'class="status' in h and "</span>" in h
        assert any(ch.isalpha() for ch in h.split("</span>")[-2])  # visible label text present


def test_asset_loader_blocks_traversal_and_degrades_gracefully():
    from app.ui.asset_loader import svg_data_uri

    assert svg_data_uri("emblem.svg").startswith("data:image/svg+xml;base64,")
    missing = svg_data_uri("does_not_exist.svg")
    assert missing.startswith("data:image/svg+xml;base64,")
    assert svg_data_uri("../../../etc/passwd") == svg_data_uri("passwd")


def test_rich_text_formats_only_after_escaping():
    out = C.rich_text_html("**1. OBSERVED:**\n- claim [EVID-000040] <script>x</script> **<b>y</b>**")
    assert "<strong>1. OBSERVED:</strong>" in out
    assert '<span class="evid-chip">EVID-000040</span>' in out
    assert "<script>" not in out and "&lt;script&gt;" in out
    assert "<b>" not in out and "<strong>&lt;b&gt;y&lt;/b&gt;</strong>" in out
    assert "<br>" in out


def test_markdown_media_neutralized_in_report_preview():
    out = C.neutralize_markdown_media("see ![track](http://evil.example/p.png) and <img src=http://x/y>")
    assert "http://evil.example/p.png" not in out
    assert "<img" not in out
    assert "[image removed: track]" in out
