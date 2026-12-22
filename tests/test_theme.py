"""
Tests for UI Theme tokens, Plotly styling, and Dark/Light Mode consistency.
"""

import pytest
import plotly.graph_objects as go
from app.ui.theme import (
    DARK_THEME,
    LIGHT_THEME,
    dark_command_template,
    light_command_template,
    get_theme_tokens,
    style_plotly_figure,
    apply_custom_css,
)


def test_theme_tokens_structure_and_keys():
    """Verify both DARK_THEME and LIGHT_THEME define all required semantic design tokens."""
    expected_keys = {
        "bg_app",
        "bg_panel",
        "bg_elevated",
        "bg_card",
        "bg_input",
        "border_subtle",
        "border_medium",
        "border_accent",
        "text_primary",
        "text_secondary",
        "text_muted",
        "accent_cyan",
        "accent_teal",
        "accent_purple",
        "accent_amber",
        "success_emerald",
        "danger_crimson",
        "chart_bg",
        "chart_grid",
        "chart_text",
        "table_bg",
        "table_header_bg",
    }
    assert expected_keys.issubset(DARK_THEME.keys())
    assert expected_keys.issubset(LIGHT_THEME.keys())


def test_get_theme_tokens():
    """Verify get_theme_tokens returns correct dictionary by mode name."""
    from app.ui import tokens as T

    dark_tokens = get_theme_tokens("dark")
    assert dark_tokens["bg_app"] == T.DARK["bg_app"]
    assert dark_tokens["text_primary"] == T.DARK["text_primary"]

    light_tokens = get_theme_tokens("light")
    assert light_tokens["bg_app"] == T.LIGHT["bg_app"]
    assert light_tokens["text_primary"] == T.LIGHT["text_primary"]

    # Default fallback should be dark
    fallback = get_theme_tokens("invalid_mode")
    assert fallback["bg_app"] == T.DARK["bg_app"]


def test_plotly_template_registration():
    """Verify custom command_dark and command_light templates are registered in plotly."""
    import plotly.io as pio
    assert "command_dark" in pio.templates
    assert "command_light" in pio.templates


def test_style_plotly_figure_dark():
    """Verify style_plotly_figure applies dark mode tokens to figure layouts."""
    fig = go.Figure(data=[go.Scatter(x=[1, 2, 3], y=[4, 5, 6])])
    styled = style_plotly_figure(fig, theme_mode="dark")

    assert styled.layout.paper_bgcolor == DARK_THEME["chart_bg"]
    assert styled.layout.plot_bgcolor == DARK_THEME["chart_bg"]
    assert styled.layout.font.color == DARK_THEME["chart_text"]
    assert styled.layout.xaxis.gridcolor == DARK_THEME["chart_grid"]
    assert styled.layout.yaxis.gridcolor == DARK_THEME["chart_grid"]


def test_style_plotly_figure_light():
    """Verify style_plotly_figure applies light mode tokens to figure layouts."""
    fig = go.Figure(data=[go.Bar(x=["A", "B"], y=[10, 20])])
    styled = style_plotly_figure(fig, theme_mode="light")

    assert styled.layout.paper_bgcolor == LIGHT_THEME["chart_bg"]
    assert styled.layout.plot_bgcolor == LIGHT_THEME["chart_bg"]
    assert styled.layout.font.color == LIGHT_THEME["chart_text"]
    assert styled.layout.xaxis.gridcolor == LIGHT_THEME["chart_grid"]
    assert styled.layout.yaxis.gridcolor == LIGHT_THEME["chart_grid"]


def test_style_plotly_figure_with_title():
    """Verify title styling does not raise error and sets title font color."""
    fig = go.Figure(data=[go.Pie(labels=["Cat A", "Cat B"], values=[40, 60])])
    fig.update_layout(title="Test Category Distribution")
    styled = style_plotly_figure(fig, theme_mode="dark")

    assert styled.layout.title.text == "Test Category Distribution"
    assert styled.layout.title.font.color == DARK_THEME["text_primary"]


def test_apply_custom_css_renders_without_exception():
    """Verify apply_custom_css generates valid CSS text for both themes without format errors."""
    apply_custom_css("dark")
    apply_custom_css("light")


def test_text_tokens_meet_wcag_aa_on_every_surface():
    """All text tokens must reach WCAG AA (4.5:1) on app, panel and elevated surfaces in both modes."""
    from app.ui import tokens as T

    for mode in ("dark", "light"):
        p = T.palette(mode)
        for surface in ("bg_app", "bg_panel", "bg_elevated", "bg_panel_alt", "bg_sunken", "bg_input"):
            for ink in ("text_primary", "text_secondary", "text_muted", "text_dim", "accent_cyan",
                        "accent_purple", "accent_amber", "success_emerald", "danger_crimson", "accent_blue",
                        "accent_magenta", "accent_teal"):
                ratio = T.contrast_ratio(p[ink], p[surface])
                assert ratio >= 4.5, f"{mode}: {ink} on {surface} = {ratio:.2f}"
        # Primary button ink on accent fill (previous defect: white on cyan = 2.1:1)
        assert T.contrast_ratio(p["on_accent"], p["accent_cyan"]) >= 4.5


def test_categorical_palette_graphical_contrast():
    """Categorical series colours need >= 3:1 against the chart background (WCAG 1.4.11)."""
    from app.ui import tokens as T

    for mode in ("dark", "light"):
        bg = T.palette(mode)["chart_bg"]
        for c in T.categorical(mode):
            assert T.contrast_ratio(c, bg) >= 3.0, f"{mode} {c}"


def test_css_defines_every_variable_it_uses():
    """Previous defect: --bg-panel-alt was referenced but never defined."""
    import re
    from app.ui.theme import build_theme_css

    for mode in ("dark", "light"):
        css = build_theme_css(mode)
        used = set(re.findall(r"var\((--[a-z0-9-]+)", css))
        defined = set(re.findall(r"(--[a-z0-9-]+)\s*:", css))
        assert used <= defined, f"{mode}: undefined CSS variables {sorted(used - defined)}"


def test_css_has_reduced_motion_and_focus_policies():
    from app.ui.theme import build_theme_css

    css = build_theme_css("dark")
    assert "prefers-reduced-motion: reduce" in css
    assert ":focus-visible" in css
    assert "forced-colors: active" in css
    assert "color: #ffffff !important" not in css  # white-on-cyan contrast defect removed


def test_sidebar_collapse_and_expand_controls_css():
    """Verify that custom CSS preserves sidebar reopen button and hides only developer actions."""
    from unittest.mock import patch

    for theme in ["dark", "light"]:
        with patch("streamlit.markdown") as mock_markdown:
            apply_custom_css(theme)
            assert mock_markdown.called
            css_content = mock_markdown.call_args[0][0]

            # 1. Expand / reopen sidebar button must be present and styled with high z-index and flex display
            assert '[data-testid="stExpandSidebarButton"]' in css_content
            assert '[data-testid="stSidebarCollapsedControl"]' in css_content
            assert "z-index: 999999 !important;" in css_content

            # 2. stToolbar must NOT be hidden with display: none
            assert '[data-testid="stToolbar"] {\n        display: none' not in css_content
            assert '[data-testid="stToolbar"] {\n        pointer-events: none' in css_content
            assert '[data-testid="stToolbar"] button {\n        pointer-events: auto' in css_content

            # 3. Only developer actions, menu, decoration, and status should be suppressed
            assert '[data-testid="stToolbarActions"],' in css_content
            assert '[data-testid="stMainMenu"],' in css_content
            assert '[data-testid="stDecoration"],' in css_content
            assert '[data-testid="stStatusWidget"] {' in css_content


def test_sidebar_expand_button_icon_styling_and_contrast():
    """Verify that sidebar expand icon elements (spans, Material symbols, SVGs) are styled with theme contrast and ligatures."""
    from unittest.mock import patch

    for theme in ["dark", "light"]:
        with patch("streamlit.markdown") as mock_markdown:
            apply_custom_css(theme)
            assert mock_markdown.called
            css_content = mock_markdown.call_args[0][0]

            # Child icon elements must be explicitly targeted to override Emotion's default faded text color
            assert '[data-testid="stExpandSidebarButton"] span,' in css_content
            assert '[data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],' in css_content
            assert '[data-testid="stExpandSidebarButton"] svg,' in css_content

            # Must enforce theme text-primary color and Material Symbols font family with ligatures
            assert 'color: var(--text-primary) !important;' in css_content
            assert 'font-family: "Material Symbols Rounded", sans-serif !important;' in css_content
            assert 'font-feature-settings: "liga" 1 !important;' in css_content
            assert '-webkit-font-feature-settings: "liga" 1 !important;' in css_content
            assert 'font-variant-ligatures: normal !important;' in css_content

            # Hover state must target icon elements and transition to accent cyan
            assert '[data-testid="stExpandSidebarButton"]:hover span,' in css_content
            assert '[data-testid="stExpandSidebarButton"]:hover [data-testid="stIconMaterial"],' in css_content
            assert 'color: var(--accent-cyan) !important;' in css_content


