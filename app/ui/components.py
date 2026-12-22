"""
Reusable UI components for the "Neon Command" design system.

SECURITY CONTRACT: every helper in this module HTML-escapes all dynamic text it receives
(database content, scraped documents, AI output, user input). Callers pass plain text. The
only exceptions are parameters explicitly named ``*_html`` which must be produced by other
helpers in this module. URLs are restricted to http/https.

Existing function names and signatures are preserved for backward compatibility.
"""

from __future__ import annotations

import html
import re
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

import streamlit as st

from app.ui import tokens as T
from app.ui.asset_loader import svg_data_uri


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------

def esc(value: Any) -> str:
    """HTML-escape any value (None -> empty string)."""
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def safe_url(url: Any) -> Optional[str]:
    """Return an escaped http(s) URL or None (blocks javascript:, data:, etc.)."""
    if not url:
        return None
    u = str(url).strip()
    if not re.match(r"^https?://", u, re.IGNORECASE):
        return None
    return html.escape(u, quote=True)


_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_EVID_RE = re.compile(r"\b(EVID-\d{6,})\b")


def rich_text_html(text: Any, chips: bool = True) -> str:
    """
    Render analyst/AI plain text safely as HTML: escape first, then apply a minimal, safe
    formatting subset (``**bold**``, line breaks, EVID tokens as citation chips). Because
    escaping happens before formatting, no markup from the input can survive.
    """
    out = esc(text).replace("\r\n", "\n")
    out = _BOLD_RE.sub(r"<strong>\1</strong>", out)
    if chips:
        out = _EVID_RE.sub(r'<span class="evid-chip">\1</span>', out)
    return out.replace("\n", "<br>")


_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]*)\)")
_MD_AUTOLINK_IMG_RE = re.compile(r"<\s*img\b[^>]*>", re.IGNORECASE)


def neutralize_markdown_media(markdown_text: Any) -> str:
    """
    Defuse markdown constructs that would make the analyst's browser fetch third-party content
    when rendering collected text (remote images = tracking / IP disclosure). Images become plain
    bracketed text; links remain as text (Streamlit renders markdown links but never fetches them).
    """
    text = "" if markdown_text is None else str(markdown_text)
    text = _MD_IMAGE_RE.sub(lambda m: f"[image removed: {m.group(1) or 'untitled'}]", text)
    return _MD_AUTOLINK_IMG_RE.sub("[image removed]", text)


def clean_html(html_text: str) -> str:
    """Strip leading/trailing whitespace from each line to prevent markdown code block parsing."""
    return "\n".join(line.strip() for line in html_text.strip().splitlines() if line.strip())


def _md(html_text: str, container: Any = None) -> None:
    target = container if container is not None else st
    target.markdown(clean_html(html_text), unsafe_allow_html=True)


def status_badge_html(kind: str, label: Optional[str] = None) -> str:
    """Status pill with icon + text + colour (never colour alone)."""
    key = (kind or "info").lower().replace(" ", "_")
    _, icon, default_label = T.STATUS.get(key, T.STATUS["info"])
    return (
        f'<span class="status {esc(key)}" role="status">'
        f'<span class="i" aria-hidden="true">{esc(icon)}</span>{esc(label or default_label)}</span>'
    )


def finding_status_html(validated: bool) -> str:
    return status_badge_html("validated" if validated else "draft")


# ---------------------------------------------------------------------------
# Page-level components
# ---------------------------------------------------------------------------

def render_workspace_header(
    title: str,
    subtitle: str,
    badge: str = "OSINT",
    eyebrow: Optional[str] = None,
):
    """Render the top command-center page header."""
    eyebrow_html = f'<div class="command-eyebrow">{esc(eyebrow)}</div>' if eyebrow else ""
    _md(f"""
    <div class="command-header" role="banner">
        <div>
            {eyebrow_html}
            <div class="command-title">{esc(title)}</div>
            <div class="command-subtitle">{esc(subtitle)}</div>
        </div>
        <div class="scope-badge">{esc(badge)}</div>
    </div>
    """)


def render_hero(
    eyebrow: str,
    title: str,
    accent: str,
    subtitle: str,
    flow_steps: Sequence[str] = ("Data", "Computation", "Evidence", "AI Synthesis", "Human Review", "Reporting"),
    human_step: str = "Human Review",
    art: str = "hero_globe.svg",
):
    """Opening composition for the Home page. Decorative art degrades gracefully."""
    # Theme-specific artwork: the dark globe is drawn for midnight surfaces and looks muddy on light ones.
    from app.ui.theme import get_theme_mode

    if get_theme_mode() == "light":
        light_variant = art.replace(".svg", "_light.svg")
        from app.ui.asset_loader import ASSET_DIR

        if (ASSET_DIR / light_variant).exists():
            art = light_variant
    steps = []
    for i, s in enumerate(flow_steps):
        cls = "step human" if s == human_step else "step"
        steps.append(f'<span class="{cls}">{esc(s)}</span>')
        if i < len(flow_steps) - 1:
            steps.append('<span aria-hidden="true">→</span>')
    _md(f"""
    <section class="hero" aria-label="Platform overview">
        <div>
            <div class="hero-eyebrow">{esc(eyebrow)}</div>
            <div class="hero-title">{esc(title)} <span class="accent">{esc(accent)}</span></div>
            <div class="hero-sub">{esc(subtitle)}</div>
            <div class="hero-flow" aria-label="Analytical workflow">{''.join(steps)}</div>
        </div>
        <div class="hero-art" aria-hidden="true"><img src="{svg_data_uri(art)}" alt=""></div>
    </section>
    """)


def render_brand_block(env_label: str = "Local development", container: Any = None):
    """Sidebar brand identity block."""
    _md(f"""
    <div class="brand">
        <img src="{svg_data_uri('emblem.svg')}" alt="Platform emblem">
        <div>
            <div class="brand-name">ODIN OPERATIONS</div>
            <div class="brand-tag">OSINT Analytics Workstation</div>
            <div class="brand-env"><span class="dot" aria-hidden="true"></span>{esc(env_label)}</div>
        </div>
    </div>
    """, container)


def render_sidebar_label(text: str, container: Any = None):
    _md(f'<div class="sb-label">{esc(text)}</div>', container)


def render_scope_card(inv: Any = None, evidence_count: int = 0, container: Any = None):
    """Compact active-investigation indicator for the sidebar."""
    if inv is None:
        _md("""
        <div class="scope-card none">
            <div class="k">Catalog scope</div>
            <div class="t">Global (unscoped) catalog</div>
            <div class="m">Select an investigation to scope analysis</div>
        </div>
        """, container)
        return
    _md(f"""
    <div class="scope-card">
        <div class="k">Active investigation · #{esc(inv.id)}</div>
        <div class="t" title="{esc(inv.title)}">{esc(inv.title)}</div>
        <div class="m">STATUS {esc(inv.status)} · EVIDENCE {esc(evidence_count)}</div>
    </div>
    """, container)


def render_investigation_banner(
    inv: Any,
    evidence_count: int = 0,
    findings_count: int = 0,
    validated_count: int = 0,
):
    """Render prominent active investigation workspace banner."""
    if not inv:
        _md("""
        <div class="neo-panel" style="border-left: 3px solid var(--border-medium);">
            <div class="neo-panel-title"><span>Current analytical context</span><span>UNSCOPED · GLOBAL CATALOG</span></div>
            <div style="font-size: 1.02rem; font-weight: 700; color: var(--text-primary);">Global platform overview</div>
            <div style="font-size: 0.82rem; color: var(--text-muted); margin-top: 2px;">No investigation is active. Select or create an investigation to scope evidence, AI synthesis and reports.</div>
        </div>
        """)
        return

    from app.investigations.scoping import is_synthetic_investigation

    synthetic = status_badge_html("synthetic") if is_synthetic_investigation(inv) else ""
    val_badge = (
        status_badge_html("validated", f"{validated_count} validated")
        if validated_count > 0 else status_badge_html("draft", "0 validated")
    )
    created = inv.created_at.strftime("%Y-%m-%d %H:%M UTC") if getattr(inv, "created_at", None) else "N/A"
    _md(f"""
    <div class="neo-panel" style="border-left: 3px solid var(--accent-cyan);">
        <div class="neo-panel-title">
            <span style="color: var(--accent-cyan);">Active investigation #{esc(inv.id)}</span>
            <span style="display:flex; gap:6px; flex-wrap:wrap;">{status_badge_html('info', str(inv.status))} {val_badge} {synthetic}</span>
        </div>
        <div style="font-family: var(--font-display); font-size: 1.18rem; font-weight: 800; color: var(--text-primary); line-height: 1.25; margin-bottom: 6px;">{esc(inv.title)}</div>
        <div style="font-size: 0.86rem; color: var(--text-muted); margin-bottom: 10px; line-height: 1.45;">
            <strong style="color: var(--text-secondary);">Research question:</strong> {esc(inv.research_question)}
        </div>
        <div style="display: flex; gap: 18px; flex-wrap: wrap; font-size: 0.74rem; color: var(--text-dim); font-family: var(--font-mono); border-top: 1px solid var(--border-subtle); padding-top: 8px;">
            <span>EVIDENCE <strong style="color: var(--accent-cyan);">{esc(evidence_count)}</strong></span>
            <span>FINDINGS <strong style="color: var(--accent-purple);">{esc(findings_count)}</strong></span>
            <span>OPENED <strong style="color: var(--text-muted);">{esc(created)}</strong></span>
        </div>
    </div>
    """)


def kpi_html(
    label: str,
    value: Any,
    sublabel: Optional[str] = None,
    kind: Optional[str] = None,
    accent: str = "var(--accent-cyan)",
) -> str:
    """
    KPI tile. ``kind`` states the epistemic nature of the number shown, e.g. "DB count",
    "computed", "sample", "n/a" — so measured, derived and unavailable values are distinguishable.
    """
    kind_html = f'<span class="kpi-kind">{esc(kind)}</span>' if kind else ""
    sub_html = f'<div class="kpi-sub">{esc(sublabel)}</div>' if sublabel else ""
    accent_css = accent if re.match(r"^(var\(--[a-z-]+\)|#[0-9a-fA-F]{3,8})$", str(accent)) else "var(--accent-cyan)"
    return (
        f'<div class="kpi" style="--kpi-accent: {accent_css};">'
        f'<div class="kpi-head"><div class="kpi-label">{esc(label)}</div>{kind_html}</div>'
        f'<div class="kpi-value">{esc(value)}</div>{sub_html}</div>'
    )


def render_kpi_grid(items: Iterable[str]):
    """Render a responsive grid from ``kpi_html`` strings."""
    _md(f'<div class="kpi-grid">{"".join(items)}</div>')


def render_metric_card(
    label: str,
    value: Any,
    sublabel: Optional[str] = None,
    border_accent: str = "var(--accent-cyan)",
):
    """Single KPI tile (legacy signature)."""
    _md(kpi_html(label, value, sublabel, accent=border_accent))


def render_section_header(
    title: str,
    subtitle: Optional[str] = None,
    badge: Optional[str] = None,
):
    """Render a clean analytical section heading."""
    badge_html = f'<span class="badge-active">{esc(badge)}</span>' if badge else ""
    sub_html = f'<div style="font-size: 0.78rem; color: var(--text-dim); margin-top: 2px;">{esc(subtitle)}</div>' if subtitle else ""
    _md(f"""
    <div style="border-bottom: 1px solid var(--border-subtle); padding-bottom: 6px; margin: 18px 0 12px 0; display: flex; justify-content: space-between; align-items: baseline; gap: 10px;">
        <div>
            <span style="font-family: var(--font-display); font-size: 0.95rem; font-weight: 800; color: var(--text-primary); letter-spacing: 0.02em;">{esc(title)}</span>
            {sub_html}
        </div>
        {badge_html}
    </div>
    """)


def render_callout(message: str, kind: str = "info", title: Optional[str] = None):
    """Inline notice with icon + optional bold title (escaped)."""
    key = kind if kind in ("info", "warning", "danger", "success", "synthetic") else "info"
    icon = {"info": "ℹ", "warning": "⚠", "danger": "⛔", "success": "✓", "synthetic": "⧉"}[key]
    title_html = f"<b>{esc(title)}</b> " if title else ""
    _md(f'<div class="callout {key}" role="note"><span class="i" aria-hidden="true">{icon}</span><div>{title_html}{esc(message)}</div></div>')


def render_citation_chip(evid_token: str) -> str:
    """Return HTML for an authoritative EVID citation chip."""
    return f'<span class="evid-chip">{esc(evid_token)}</span>'


def render_taxonomy_pill(tax_type: str) -> str:
    """Return HTML for a 4-part analytical taxonomy indicator."""
    cls_map = {
        "OBSERVED": "tax-observed",
        "COMPUTED": "tax-computed",
        "INTERPRETED": "tax-interpreted",
        "NOT_ESTABLISHED": "tax-not-established",
        "NOT ESTABLISHED": "tax-not-established",
    }
    upper = str(tax_type or "").upper()
    css_cls = cls_map.get(upper, "tax-observed")
    return f'<span class="taxonomy-pill {css_cls}">{esc(upper)}</span>'


def render_evidence_card_html(
    ev_id: str,
    excerpt: str,
    prov: Dict[str, Any],
    evidence_type: str = "text_excerpt",
    analyst_notes: Optional[str] = None,
    scope_tag: Optional[str] = None,
    integrity: Optional[Dict[str, Any]] = None,
    synthetic: bool = False,
    extra_badges_html: str = "",
    collected_label: str = "COLLECTED",
) -> str:
    """
    Return escaped HTML for an evidence card with provenance (and optional integrity check).

    ``synthetic=True`` labels synthetic seed documents, whose stored hash intentionally uses the
    seeder's scheme (text + counter + timestamp), as "synthetic fixture hash scheme" rather than as
    a tampering signal. ``extra_badges_html`` must be built with ``status_badge_html``.
    """
    scope_badge = status_badge_html("info", scope_tag) if scope_tag else ""
    author = prov.get("author")
    author_str = f"@{author}" if author else "unknown"
    pub_ts = prov.get("publication_timestamp") or "N/A"
    coll_ts = prov.get("collected_at") or "N/A"
    hash_str = str(prov.get("content_hash_sha256") or "N/A")[:16]
    url = safe_url(prov.get("source_url"))
    raw_url = str(prov.get("source_url") or "")
    url_display = esc((raw_url[:55] + "…") if len(raw_url) > 55 else raw_url) or "N/A"
    url_html = (
        f'<a href="{url}" target="_blank" rel="noopener noreferrer nofollow">{url_display}</a>' if url else url_display
    )
    notes_html = (
        f'<div style="font-size: 0.74rem; color: var(--text-dim); margin-top: 6px;"><strong>Notes:</strong> {esc(analyst_notes)}</div>'
        if analyst_notes else ""
    )
    integrity_html = ""
    if integrity:
        hs = integrity.get("hash_status", "unavailable")
        xs = integrity.get("excerpt_status", "unavailable")
        if synthetic and hs == "mismatch":
            hash_badge = status_badge_html("synthetic", "synthetic fixture hash scheme")
        else:
            hash_badge = status_badge_html(
                "validated" if hs == "verified" else ("unsupported" if hs == "mismatch" else "not_established"),
                {"verified": "hash verified", "mismatch": "hash mismatch", "erased": "source erased on request"}.get(hs, "hash unavailable"),
            )
        ex_badge = status_badge_html(
            "validated" if xs in ("exact", "normalized") else ("unsupported" if xs == "not_found" else "not_established"),
            {"exact": "excerpt in source", "normalized": "excerpt in source (normalized)", "not_found": "excerpt not in source", "erased": "excerpt erased"}.get(xs, "excerpt unchecked"),
        )
        integrity_html = f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:6px;">{hash_badge}{ex_badge}{extra_badges_html}</div>'
    elif extra_badges_html:
        integrity_html = f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin-top:6px;">{extra_badges_html}</div>'
    if synthetic and "synthetic" not in integrity_html:
        scope_badge = scope_badge + status_badge_html("synthetic")

    return clean_html(f"""
    <div class="evid-card">
        <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;">
            <div style="display:flex; gap:6px; align-items:center;">{render_citation_chip(ev_id)}{scope_badge}</div>
            <span style="font-size: 0.70rem; color: var(--text-dim); font-family: var(--font-mono);">TYPE {esc(evidence_type)}</span>
        </div>
        <div class="excerpt">“{esc(excerpt)}”</div>
        <div class="telemetry-box">
            <div style="display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 4px;">
                <div>SOURCE <strong style="color: var(--text-secondary);">{esc(prov.get('source_name', 'Direct'))}</strong> ({esc(prov.get('platform', 'unknown'))})</div>
                <div>AUTHOR <strong style="color: var(--accent-cyan);">{esc(author_str)}</strong></div>
                <div>PUBLISHED <span style="color: var(--text-muted);">{esc(pub_ts)}</span></div>
                <div>{esc(collected_label)} <span style="color: var(--text-muted);">{esc(coll_ts)}</span></div>
            </div>
            <div style="margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">
                SHA-256 <code>{esc(hash_str)}…</code> · URL {url_html}
            </div>
        </div>
        {integrity_html}
        {notes_html}
    </div>
    """)


def render_ai_output_html(
    response_text: str,
    provider: str = "",
    model: str = "",
    latency_ms: Optional[float] = None,
    citations: Optional[List[str]] = None,
    audit: Optional[Dict[str, Any]] = None,
    scope_label: Optional[str] = None,
) -> str:
    """
    Escaped, visually distinct AI-output block. Never implies human validation: the header
    always carries an "AI-GENERATED · NOT VALIDATED" status badge.
    """
    cites = citations or []
    chips = " ".join(render_citation_chip(c) for c in cites) or '<span style="color: var(--text-dim);">none</span>'
    lat = f" · {latency_ms:.0f} ms" if isinstance(latency_ms, (int, float)) else ""
    foot_bits = []
    if audit:
        inv = audit.get("invalid_citations") or []
        uncited = audit.get("uncited_observed_statements") or []
        if inv:
            foot_bits.append(status_badge_html("unsupported", f"{len(inv)} citation(s) excluded"))
        if uncited:
            foot_bits.append(status_badge_html("not_established", f"{len(uncited)} uncited observed statement(s)"))
        if not inv and not uncited and cites:
            scoped = audit.get("investigation_id") is not None
            foot_bits.append(status_badge_html(
                "observed",
                "citations checked against case evidence" if scoped else "citations checked against evidence registry (global scope)",
            ))
    scope_html = f" · {esc(scope_label)}" if scope_label else ""
    # Preserve paragraphs: clean_html drops blank lines, so encode line breaks explicitly.
    body_html = rich_text_html(response_text)
    return clean_html(f"""
    <div class="ai-block" role="region" aria-label="AI-generated analysis">
        <div class="ai-block-head">
            <span>{status_badge_html('interpreted', 'AI-generated · not validated')}</span>
            <span>{esc(provider)} {esc(model)}{esc(lat)}{scope_html}</span>
        </div>
        <div class="ai-block-body" style="white-space: normal;">{body_html}</div>
        <div class="ai-block-foot">CITATIONS {chips} <span style="display:inline-flex; gap:6px; flex-wrap:wrap; margin-left:6px;">{''.join(foot_bits)}</span></div>
    </div>
    """)


def render_empty_state(
    title: str,
    message: str,
    icon: str = "🔍",
):
    """Render clean empty-state container."""
    _md(f"""
    <div class="empty" role="status">
        <div class="i" aria-hidden="true">{esc(icon)}</div>
        <div class="t">{esc(title)}</div>
        <div class="m">{esc(message)}</div>
    </div>
    """)


def render_capability_tiles(items: Sequence[Tuple[str, str, str, str]]):
    """Capability tiles: (icon, title, description, note)."""
    tiles = "".join(
        f'<div class="cap"><div class="h"><span aria-hidden="true">{esc(i)}</span>{esc(t)}</div>'
        f'<div class="d">{esc(d)}</div><div class="n">{esc(n)}</div></div>'
        for i, t, d, n in items
    )
    _md(f'<div class="cap-grid">{tiles}</div>')
