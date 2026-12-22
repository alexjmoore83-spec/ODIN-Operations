"""
UI Theme and Styling module — "Neon Command" design system.

All colours, fonts, radii and motion values come from ``app.ui.tokens`` (single source of
truth). This module turns those tokens into:
  * CSS custom properties + Streamlit widget overrides (``apply_custom_css``)
  * Plotly templates ``command_dark`` / ``command_light`` (``style_plotly_figure``)
  * map and network styling helpers used by the chart pages

Dark mode is the flagship experience; light mode is a fully supported, legible counterpart.
"""

import streamlit as st
import plotly.graph_objects as go
import plotly.io as pio
from functools import lru_cache
from typing import Dict, Any, Optional

from app.ui import tokens as T
from app.ui.asset_loader import svg_data_uri

# Semantic colour palettes (legacy names preserved for existing callers / tests)
DARK_THEME = dict(T.DARK)
LIGHT_THEME = dict(T.LIGHT)


PALETTE = {
    "bg_darkest": DARK_THEME["bg_app"],
    "bg_panel": DARK_THEME["bg_panel"],
    "bg_elevated": DARK_THEME["bg_elevated"],
    "border_subtle": DARK_THEME["border_subtle"],
    "border_cyan": DARK_THEME["border_accent"],
    "border_amber": DARK_THEME["border_amber"],
    "text_primary": DARK_THEME["text_primary"],
    "text_muted": DARK_THEME["text_muted"],
    "text_dim": DARK_THEME["text_dim"],
    "accent_cyan": DARK_THEME["accent_cyan"],
    "accent_teal": DARK_THEME["accent_teal"],
    "accent_purple": DARK_THEME["accent_purple"],
    "success_emerald": DARK_THEME["success_emerald"],
    "warning_amber": DARK_THEME["accent_amber"],
    "danger_crimson": DARK_THEME["danger_crimson"],
}

# Configure dark Plotly template
dark_command_template = go.layout.Template()
dark_command_template.layout = go.Layout(
    font=dict(family="system-ui, -apple-system, Segoe UI, Roboto, monospace", size=11, color=DARK_THEME["chart_text"]),
    plot_bgcolor=DARK_THEME["chart_bg"],
    paper_bgcolor=DARK_THEME["chart_bg"],
    legend=dict(font=dict(color=DARK_THEME["chart_text"], size=10)),
    hoverlabel=dict(
        bgcolor=DARK_THEME["bg_panel"],
        bordercolor=DARK_THEME["border_accent"],
        font=dict(family="system-ui, -apple-system, Segoe UI, Roboto, monospace", color=DARK_THEME["text_primary"], size=11),
    ),
    margin=dict(l=35, r=25, t=35, b=35),
    xaxis=dict(
        gridcolor=DARK_THEME["chart_grid"],
        zerolinecolor=DARK_THEME["border_medium"],
        tickfont=dict(color=DARK_THEME["chart_text"]),
        title=dict(font=dict(color=DARK_THEME["text_primary"])),
    ),
    yaxis=dict(
        gridcolor=DARK_THEME["chart_grid"],
        zerolinecolor=DARK_THEME["border_medium"],
        tickfont=dict(color=DARK_THEME["chart_text"]),
        title=dict(font=dict(color=DARK_THEME["text_primary"])),
    ),
    colorway=["#38bdf8", "#2dd4bf", "#f59e0b", "#a855f7", "#ec4899", "#10b981", "#6366f1"],
)
dark_command_template.layout.update(
    font=dict(family=T.FONT_UI, size=11, color=DARK_THEME["chart_text"]),
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor=DARK_THEME["chart_bg"],
    hoverlabel=dict(
        bgcolor=DARK_THEME["bg_elevated"],
        bordercolor=DARK_THEME["accent_cyan"],
        font=dict(family=T.FONT_MONO, color=DARK_THEME["text_primary"], size=11),
    ),
    xaxis=dict(gridcolor=DARK_THEME["chart_grid"], zerolinecolor=DARK_THEME["border_medium"], linecolor=DARK_THEME["border_medium"]),
    yaxis=dict(gridcolor=DARK_THEME["chart_grid"], zerolinecolor=DARK_THEME["border_medium"], linecolor=DARK_THEME["border_medium"]),
    colorway=T.categorical("dark"),
    colorscale=dict(sequential=T.sequential("dark")),
)
pio.templates["command_dark"] = dark_command_template

# Configure light Plotly template
light_command_template = go.layout.Template()
light_command_template.layout = go.Layout(
    font=dict(family="system-ui, -apple-system, Segoe UI, Roboto, monospace", size=11, color=LIGHT_THEME["chart_text"]),
    plot_bgcolor=LIGHT_THEME["chart_bg"],
    paper_bgcolor=LIGHT_THEME["chart_bg"],
    legend=dict(font=dict(color=LIGHT_THEME["chart_text"], size=10)),
    hoverlabel=dict(
        bgcolor=LIGHT_THEME["bg_panel"],
        bordercolor=LIGHT_THEME["border_accent"],
        font=dict(family="system-ui, -apple-system, Segoe UI, Roboto, monospace", color=LIGHT_THEME["text_primary"], size=11),
    ),
    margin=dict(l=35, r=25, t=35, b=35),
    xaxis=dict(
        gridcolor=LIGHT_THEME["chart_grid"],
        zerolinecolor=LIGHT_THEME["border_medium"],
        tickfont=dict(color=LIGHT_THEME["chart_text"]),
        title=dict(font=dict(color=LIGHT_THEME["text_primary"])),
    ),
    yaxis=dict(
        gridcolor=LIGHT_THEME["chart_grid"],
        zerolinecolor=LIGHT_THEME["border_medium"],
        tickfont=dict(color=LIGHT_THEME["chart_text"]),
        title=dict(font=dict(color=LIGHT_THEME["text_primary"])),
    ),
    colorway=["#0284c7", "#0d9488", "#d97706", "#7e22ce", "#db2777", "#059669", "#4f46e5"],
)
light_command_template.layout.update(
    font=dict(family=T.FONT_UI, size=11, color=LIGHT_THEME["chart_text"]),
    paper_bgcolor="rgba(0,0,0,0)",
    plot_bgcolor=LIGHT_THEME["chart_bg"],
    hoverlabel=dict(
        bgcolor=LIGHT_THEME["bg_panel"],
        bordercolor=LIGHT_THEME["accent_cyan"],
        font=dict(family=T.FONT_MONO, color=LIGHT_THEME["text_primary"], size=11),
    ),
    xaxis=dict(gridcolor=LIGHT_THEME["chart_grid"], zerolinecolor=LIGHT_THEME["border_medium"], linecolor=LIGHT_THEME["border_medium"]),
    yaxis=dict(gridcolor=LIGHT_THEME["chart_grid"], zerolinecolor=LIGHT_THEME["border_medium"], linecolor=LIGHT_THEME["border_medium"]),
    colorway=T.categorical("light"),
    colorscale=dict(sequential=T.sequential("light")),
)
pio.templates["command_light"] = light_command_template

pio.templates.default = "command_dark"


def get_theme_mode() -> str:
    """Retrieve active theme mode ('dark' or 'light') considering query params, session state, and default."""
    if hasattr(st, "query_params") and "theme" in st.query_params:
        param = str(st.query_params.get("theme", "")).lower()
        if param in ["dark", "light"]:
            st.session_state["theme_mode"] = param
            return param

    if "theme_mode" in st.session_state:
        val = str(st.session_state["theme_mode"]).lower()
        if val in ["dark", "light"]:
            return val

    return "dark"


def set_theme_mode(mode: str):
    """Set active theme mode and sync with query params."""
    mode = mode.lower()
    if mode in ["dark", "light"]:
        st.session_state["theme_mode"] = mode
        if hasattr(st, "query_params"):
            st.query_params["theme"] = mode


def get_theme_tokens(mode: Optional[str] = None) -> Dict[str, str]:
    """Retrieve semantic token map for specified or currently active theme mode."""
    if not mode:
        mode = get_theme_mode()
    return LIGHT_THEME if mode == "light" else DARK_THEME


def style_plotly_figure(fig, theme_mode: Optional[str] = None):
    """
    Apply centralized theme styling to any Plotly figure according to active dark/light mode.
    Ensures paper and plot backgrounds, fonts, grids, and axes match the application theme.
    """
    if fig is None:
        return None

    if theme_mode is None:
        theme_mode = get_theme_mode()

    tokens = get_theme_tokens(theme_mode)
    template_name = "command_light" if theme_mode == "light" else "command_dark"

    fig.update_layout(
        template=template_name,
        paper_bgcolor=tokens["chart_bg"],
        plot_bgcolor=tokens["chart_bg"],
        font=dict(family=T.FONT_UI, color=tokens["chart_text"]),
        hoverlabel=dict(
            bgcolor=tokens["bg_elevated"],
            bordercolor=tokens["accent_cyan"],
            font=dict(family=T.FONT_MONO, color=tokens["text_primary"], size=11),
        ),
    )

    # Force legend text color to be high-contrast and readable
    if hasattr(fig.layout, "legend") and fig.layout.legend:
        curr_legend = fig.layout.legend.to_plotly_json()
        curr_font = curr_legend.get("font", {})
        curr_font["color"] = tokens["chart_text"]
        if "size" not in curr_font:
            curr_font["size"] = 10
        fig.update_layout(legend=dict(font=curr_font))
    else:
        fig.update_layout(legend=dict(font=dict(color=tokens["chart_text"], size=10)))

    # If the layout has a title, ensure high-contrast title text color
    if hasattr(fig.layout, "title") and fig.layout.title and getattr(fig.layout.title, "text", None):
        fig.update_layout(title_font_color=tokens["text_primary"])

    # Update axis grid, zerolines, tick fonts, and title fonts
    fig.update_xaxes(
        gridcolor=tokens["chart_grid"],
        zerolinecolor=tokens["border_medium"],
        tickfont=dict(color=tokens["chart_text"], size=10),
        title_font=dict(color=tokens["text_primary"], size=11),
    )
    fig.update_yaxes(
        gridcolor=tokens["chart_grid"],
        zerolinecolor=tokens["border_medium"],
        tickfont=dict(color=tokens["chart_text"], size=10),
        title_font=dict(color=tokens["text_primary"], size=11),
    )

    # Update annotations (e.g. peak markers or event callouts)
    if hasattr(fig.layout, "annotations") and fig.layout.annotations:
        for ann in fig.layout.annotations:
            if hasattr(ann, "font") and ann.font:
                ann.font.color = tokens["text_primary"]
            else:
                ann.font = dict(color=tokens["text_primary"])

    # Update colorbars if present on traces
    if hasattr(fig, "data") and fig.data:
        for tr in fig.data:
            if hasattr(tr, "colorbar") and tr.colorbar:
                if hasattr(tr.colorbar, "title") and tr.colorbar.title:
                    tr.colorbar.title.font = dict(color=tokens["chart_text"], size=10)
                tr.colorbar.tickfont = dict(color=tokens["chart_text"], size=9)
            # In light mode, ensure scatter/pie text labels are not faint white/gray
            if theme_mode == "light" and hasattr(tr, "textfont") and tr.textfont:
                tf_color = getattr(tr.textfont, "color", None)
                if tf_color in ["#f8fafc", "#ffffff", "#FFFFFF", "#cbd5e1", "#E8EEFF", "white", "rgb(255,255,255)"]:
                    tr.textfont.color = tokens["chart_text"]

    # Geospatial / scattergeo map canvas styling
    if hasattr(fig.layout, "geo") and fig.layout.geo:
        fig.update_geos(**map_geo_style(theme_mode))

    return fig


def map_geo_style(theme_mode: Optional[str] = None) -> Dict[str, Any]:
    """Token-driven styling for Plotly geo maps (Scattergeo)."""
    tk = get_theme_tokens(theme_mode or get_theme_mode())
    return dict(
        bgcolor=tk["chart_bg"],
        lakecolor=tk["map_lake"],
        landcolor=tk["map_land"],
        coastlinecolor=tk["map_coast"],
        countrycolor=tk["map_country"],
        subunitcolor=tk["map_country"],
        showocean=True,
        oceancolor=tk["map_ocean"],
        showcountries=True,
        showland=True,
        showlakes=True,
    )


def categorical_colors(theme_mode: Optional[str] = None):
    """Colour-blind-safe categorical palette for the active theme."""
    return list(T.categorical(theme_mode or get_theme_mode()))


def sequential_colorscale(theme_mode: Optional[str] = None):
    """Perceptually ordered intensity scale (replaces Viridis, which vanishes on dark panels)."""
    return [list(stop) for stop in T.sequential(theme_mode or get_theme_mode())]


def network_style(theme_mode: Optional[str] = None) -> Dict[str, Any]:
    """Shared styling values for node-link diagrams."""
    mode = theme_mode or get_theme_mode()
    tk = get_theme_tokens(mode)
    return {
        "edge_color": tk["border_medium"],
        "edge_opacity": 0.55,
        "node_outline": tk["bg_app"],
        "node_label": tk["text_secondary"],
        "focus_ring": tk["accent_cyan"],
        "focus_halo": f"rgba({tk['accent_cyan_rgb'].replace(' ', ',')},0.22)",
        "categorical": list(T.categorical(mode)),
        "colorscale": sequential_colorscale(mode),
    }


def apply_custom_css(theme_mode: Optional[str] = None):
    """Inject CSS custom properties and theme-responsive styles for the command center UI."""
    if theme_mode is None:
        theme_mode = get_theme_mode()
    st.markdown(build_theme_css(theme_mode), unsafe_allow_html=True)


@lru_cache(maxsize=4)
def build_theme_css(theme_mode: str) -> str:
    """Build (and cache per mode) the full stylesheet. Pure function of the design tokens."""
    tokens = get_theme_tokens("light" if theme_mode == "light" else "dark")

    css = f"""
    <style>
    /* CSS Custom Properties (Theme Tokens) */
    :root {{
        --bg-app: {tokens["bg_app"]};
        --bg-panel: {tokens["bg_panel"]};
        --bg-elevated: {tokens["bg_elevated"]};
        --bg-card: {tokens["bg_card"]};
        --bg-input: {tokens["bg_input"]};
        --border-subtle: {tokens["border_subtle"]};
        --border-medium: {tokens["border_medium"]};
        --border-accent: {tokens["border_accent"]};
        --border-amber: {tokens["border_amber"]};
        --text-primary: {tokens["text_primary"]};
        --text-secondary: {tokens["text_secondary"]};
        --text-muted: {tokens["text_muted"]};
        --text-dim: {tokens["text_dim"]};
        --accent-cyan: {tokens["accent_cyan"]};
        --accent-teal: {tokens["accent_teal"]};
        --accent-purple: {tokens["accent_purple"]};
        --accent-amber: {tokens["accent_amber"]};
        --success-emerald: {tokens["success_emerald"]};
        --danger-crimson: {tokens["danger_crimson"]};
        --chart-bg: {tokens["chart_bg"]};
        --chart-grid: {tokens["chart_grid"]};
        --chart-text: {tokens["chart_text"]};
        --table-bg: {tokens["table_bg"]};
        --table-header-bg: {tokens["table_header_bg"]};
        --header-grad-start: {tokens["header_grad_start"]};
        --header-grad-end: {tokens["header_grad_end"]};
        --bg-panel-alt: {tokens["bg_panel_alt"]};
        --bg-sunken: {tokens["bg_sunken"]};
        --on-accent: {tokens["on_accent"]};
        --accent-blue: {tokens["accent_blue"]};
        --accent-magenta: {tokens["accent_magenta"]};
        --cyan-rgb: {tokens["accent_cyan_rgb"]};
        --blue-rgb: {tokens["accent_blue_rgb"]};
        --purple-rgb: {tokens["accent_purple_rgb"]};
        --magenta-rgb: {tokens["accent_magenta_rgb"]};
        --amber-rgb: {tokens["accent_amber_rgb"]};
        --success-rgb: {tokens["success_rgb"]};
        --danger-rgb: {tokens["danger_rgb"]};
        --font-ui: {T.FONT_UI};
        --font-display: {T.FONT_DISPLAY};
        --font-mono: {T.FONT_MONO};
        --radius-xs: {T.RADIUS["xs"]};
        --radius-sm: {T.RADIUS["sm"]};
        --radius-md: {T.RADIUS["md"]};
        --radius-lg: {T.RADIUS["lg"]};
        --radius-pill: {T.RADIUS["pill"]};
        --kpi-accent: var(--accent-cyan);
        --motion-fast: {T.MOTION["fast"]};
        --motion-base: {T.MOTION["base"]};
        --ease: {T.MOTION["ease"]};
        --glow-sm: 0 0 0 1px rgb(var(--cyan-rgb) / {"0.35" if theme_mode != "light" else "0.25"}), 0 0 10px rgb(var(--cyan-rgb) / {"0.18" if theme_mode != "light" else "0.08"});
        --glow-md: 0 0 0 1px rgb(var(--cyan-rgb) / {"0.55" if theme_mode != "light" else "0.35"}), 0 0 18px rgb(var(--cyan-rgb) / {"0.28" if theme_mode != "light" else "0.12"});
        --glow-violet: 0 0 0 1px rgb(var(--purple-rgb) / 0.45), 0 0 16px rgb(var(--purple-rgb) / {"0.22" if theme_mode != "light" else "0.10"});
        --shadow-panel: {"0 1px 0 rgb(255 255 255 / 0.03) inset, 0 10px 30px rgb(0 0 0 / 0.35)" if theme_mode != "light" else "0 1px 2px rgb(15 23 42 / 0.06), 0 6px 18px rgb(15 23 42 / 0.06)"};
        --backdrop-image: url("{svg_data_uri("backdrop_light.svg" if theme_mode == "light" else "backdrop_dark.svg")}");
    }}

    /* Base application background and typography */
    .stApp {{
        background-color: var(--bg-app) !important;
        color: var(--text-primary) !important;
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif;
    }}

    /* Sidebar styling */
    [data-testid="stSidebar"] {{
        background-color: var(--bg-panel) !important;
        border-right: 1px solid var(--border-subtle) !important;
    }}
    [data-testid="stSidebar"] .stMarkdown,
    [data-testid="stSidebar"] span,
    [data-testid="stSidebar"] label {{
        color: var(--text-primary);
    }}

    /* Transparent Streamlit header bar with theme-aware navigation controls */
    header[data-testid="stHeader"] {{
        background: transparent !important;
        border: none !important;
        height: 2.75rem !important;
        z-index: 99 !important;
        color: var(--text-primary) !important;
        pointer-events: none !important;
    }}
    header[data-testid="stHeader"] button,
    header[data-testid="stHeader"] button span,
    header[data-testid="stHeader"] svg {{
        color: var(--text-primary) !important;
        fill: var(--text-primary) !important;
        pointer-events: auto !important;
    }}
    /* Hide Streamlit developer actions, menu, status and decoration while preserving toolbar for navigation controls */
    [data-testid="stToolbarActions"],
    [data-testid="stMainMenu"],
    [data-testid="stDecoration"],
    [data-testid="stStatusWidget"] {{
        display: none !important;
    }}
    /* Ensure toolbar container is transparent and allows pointer interaction on child buttons */
    [data-testid="stToolbar"] {{
        pointer-events: none !important;
        background: transparent !important;
    }}
    [data-testid="stToolbar"] button {{
        pointer-events: auto !important;
    }}
    /* Reopen / Expand sidebar control styling */
    [data-testid="stExpandSidebarButton"],
    [data-testid="stSidebarCollapsedControl"] {{
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        background: var(--bg-panel) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 4px !important;
        color: var(--text-primary) !important;
        cursor: pointer !important;
        z-index: 999999 !important;
        pointer-events: auto !important;
        transition: all 0.15s ease-in-out !important;
        min-width: 1.75rem !important;
        min-height: 1.75rem !important;
    }}
    [data-testid="stExpandSidebarButton"]:hover,
    [data-testid="stSidebarCollapsedControl"]:hover {{
        background: var(--bg-elevated) !important;
        border-color: var(--accent-cyan) !important;
        color: var(--accent-cyan) !important;
    }}
    /* Child icon styling: spans, Material symbols, and SVGs with theme contrast & ligature support */
    [data-testid="stExpandSidebarButton"] span,
    [data-testid="stExpandSidebarButton"] [data-testid="stIconMaterial"],
    [data-testid="stExpandSidebarButton"] svg,
    [data-testid="stSidebarCollapsedControl"] span,
    [data-testid="stSidebarCollapsedControl"] [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapsedControl"] svg {{
        color: var(--text-primary) !important;
        fill: var(--text-primary) !important;
        font-family: "Material Symbols Rounded", sans-serif !important;
        font-feature-settings: "liga" 1 !important;
        -webkit-font-feature-settings: "liga" 1 !important;
        font-variant-ligatures: normal !important;
        text-rendering: optimizeLegibility !important;
        -webkit-font-smoothing: antialiased !important;
        line-height: 1 !important;
        font-size: 1.25rem !important;
        display: inline-flex !important;
        align-items: center !important;
        justify-content: center !important;
        transition: color 0.15s ease-in-out !important;
    }}
    [data-testid="stExpandSidebarButton"]:hover span,
    [data-testid="stExpandSidebarButton"]:hover [data-testid="stIconMaterial"],
    [data-testid="stExpandSidebarButton"]:hover svg,
    [data-testid="stSidebarCollapsedControl"]:hover span,
    [data-testid="stSidebarCollapsedControl"]:hover [data-testid="stIconMaterial"],
    [data-testid="stSidebarCollapsedControl"]:hover svg {{
        color: var(--accent-cyan) !important;
        fill: var(--accent-cyan) !important;
    }}

    /* Intentional top margin ensuring command-center header is completely unclipped across all major pages */
    .block-container {{
        padding-top: 3.0rem !important;
        padding-bottom: 2.5rem;
        padding-left: 2rem;
        padding-right: 2rem;
        max-width: 98rem;
    }}

    /* Command Center Header Bar */
    .command-header {{
        background: linear-gradient(90deg, var(--header-grad-start) 0%, var(--header-grad-end) 100%) !important;
        border: 1px solid var(--border-medium) !important;
        border-left: 4px solid var(--accent-cyan) !important;
        padding: 14px 20px;
        border-radius: 6px;
        margin-top: 0;
        margin-bottom: 18px;
        display: flex;
        justify-content: space-between;
        align-items: center;
        overflow: visible !important;
        box-sizing: border-box;
    }}
    .command-title {{
        font-size: 1.25rem;
        font-weight: 800;
        letter-spacing: 0.04em;
        color: var(--text-primary) !important;
        text-transform: uppercase;
        margin: 0;
        line-height: 1.35;
        overflow: visible !important;
    }}
    .command-subtitle {{
        font-size: 0.78rem;
        color: var(--text-muted) !important;
        letter-spacing: 0.05em;
        text-transform: uppercase;
        margin-top: 4px;
        line-height: 1.35;
        overflow: visible !important;
    }}
    .scope-badge {{
        font-size: 0.68rem;
        font-weight: 700;
        padding: 2px 8px;
        border-radius: 3px;
        background: var(--bg-elevated) !important;
        color: var(--accent-cyan) !important;
        border: 1px solid var(--border-accent) !important;
        letter-spacing: 0.08em;
        text-transform: uppercase;
    }}

    /* Intelligence Metric Cards */
    .intel-metric-card {{
        background: var(--bg-panel) !important;
        border: 1px solid var(--border-subtle) !important;
        border-top: 2px solid var(--accent-cyan) !important;
        border-radius: 6px;
        padding: 12px 16px;
        margin-bottom: 8px;
        transition: border-color 0.2s ease;
    }}
    .intel-metric-card:hover {{
        border-color: var(--border-accent) !important;
    }}
    .intel-metric-label {{
        font-size: 0.72rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: var(--text-muted) !important;
        margin-bottom: 4px;
    }}
    .intel-metric-val {{
        font-size: 1.75rem;
        font-weight: 800;
        color: var(--text-primary) !important;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        line-height: 1.1;
    }}
    .intel-metric-sub {{
        font-size: 0.72rem;
        color: var(--text-dim) !important;
        margin-top: 4px;
    }}

    /* Native Streamlit st.metric */
    [data-testid="stMetric"] {{
        background: var(--bg-panel) !important;
        border: 1px solid var(--border-subtle) !important;
        border-top: 2px solid var(--accent-cyan) !important;
        border-radius: 6px;
        padding: 12px 16px !important;
        transition: border-color 0.2s ease;
    }}
    [data-testid="stMetric"]:hover {{
        border-color: var(--border-accent) !important;
    }}
    [data-testid="stMetricLabel"],
    [data-testid="stMetricLabel"] * {{
        color: var(--text-muted) !important;
        font-size: 0.72rem !important;
        font-weight: 700 !important;
        text-transform: uppercase !important;
        letter-spacing: 0.06em !important;
    }}
    [data-testid="stMetricValue"],
    [data-testid="stMetricValue"] * {{
        color: var(--text-primary) !important;
        font-size: 1.75rem !important;
        font-weight: 800 !important;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace !important;
        line-height: 1.1 !important;
    }}
    [data-testid="stMetricDelta"],
    [data-testid="stMetricDelta"] * {{
        color: var(--text-secondary) !important;
    }}

    /* Inline Code and Dividers */
    code {{
        background: var(--bg-panel-alt) !important;
        color: var(--accent-cyan) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 4px;
        padding: 2px 6px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace !important;
        font-size: 0.85em;
    }}
    hr, [data-testid="stDivider"] {{
        border-color: var(--border-subtle) !important;
        border-top-color: var(--border-subtle) !important;
    }}

    /* Modular Panels */
    .intel-panel {{
        background: var(--bg-panel) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 6px;
        padding: 16px;
        margin-bottom: 16px;
        color: var(--text-primary) !important;
    }}
    .intel-panel-header {{
        font-size: 0.82rem;
        font-weight: 700;
        text-transform: uppercase;
        letter-spacing: 0.06em;
        color: var(--accent-cyan) !important;
        border-bottom: 1px solid var(--border-subtle) !important;
        padding-bottom: 8px;
        margin-bottom: 12px;
        display: flex;
        justify-content: space-between;
        align-items: center;
    }}

    /* EVID Chips */
    .evid-chip {{
        font-family: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
        background: var(--bg-app) !important;
        color: var(--accent-cyan) !important;
        padding: 2px 7px;
        border-radius: 4px;
        font-weight: 700;
        font-size: 0.78rem;
        border: 1px solid var(--border-accent) !important;
        display: inline-block;
        margin-right: 4px;
        margin-bottom: 4px;
        letter-spacing: 0.02em;
    }}

    /* Status & Validation Badges */
    .badge-validated {{
        background: rgba(16, 185, 129, 0.15) !important;
        color: var(--success-emerald) !important;
        border: 1px solid var(--success-emerald) !important;
        padding: 2px 8px;
        border-radius: 4px;
        font-size: 0.72rem;
        font-weight: 700;
        letter-spacing: 0.05em;
        text-transform: uppercase;
    }}
    .badge-unvalidated {{
        background: rgba(245, 158, 11, 0.15) !important;
        color: var(--accent-amber) !important;
        border: 1px solid var(--border-amber) !important;
        padding: 2px 8px;
        border-radius: 4px;
        font-size: 0.72rem;
        font-weight: 700;
        letter-spacing: 0.05em;
        text-transform: uppercase;
    }}
    .badge-active {{
        background: rgba(56, 189, 248, 0.15) !important;
        color: var(--accent-cyan) !important;
        border: 1px solid var(--border-accent) !important;
        padding: 2px 8px;
        border-radius: 4px;
        font-size: 0.72rem;
        font-weight: 700;
        letter-spacing: 0.05em;
        text-transform: uppercase;
    }}

    /* Epistemic Taxonomy Pills */
    .taxonomy-pill {{
        display: inline-block;
        font-size: 0.70rem;
        font-weight: 800;
        padding: 2px 8px;
        border-radius: 3px;
        letter-spacing: 0.06em;
        text-transform: uppercase;
        margin-right: 6px;
    }}
    .tax-observed {{
        background: rgba(56, 189, 248, 0.15) !important;
        color: var(--accent-cyan) !important;
        border: 1px solid var(--border-accent) !important;
    }}
    .tax-computed {{
        background: rgba(168, 85, 247, 0.15) !important;
        color: var(--accent-purple) !important;
        border: 1px solid var(--accent-purple) !important;
    }}
    .tax-interpreted {{
        background: rgba(245, 158, 11, 0.15) !important;
        color: var(--accent-amber) !important;
        border: 1px solid var(--border-amber) !important;
    }}
    .tax-not-established {{
        background: rgba(239, 68, 68, 0.15) !important;
        color: var(--danger-crimson) !important;
        border: 1px solid var(--danger-crimson) !important;
    }}

    /* Telemetry & Provenance boxes */
    .telemetry-box {{
        background: var(--bg-app) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 5px;
        padding: 10px 14px;
        font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
        font-size: 0.76rem;
        color: var(--text-muted) !important;
        line-height: 1.6;
    }}

    /* Streamlit Tabs (React-Aria & BaseWeb) */
    [data-testid="stTabs"] div[role="tablist"],
    .stTabs [role="tablist"],
    .stTabs [data-baseweb="tab-list"] {{
        background-color: var(--bg-panel) !important;
        border-bottom: 1px solid var(--border-medium) !important;
        gap: 6px !important;
        padding: 4px 6px !important;
        border-radius: 6px 6px 0 0 !important;
    }}
    /* Inactive Tab */
    [data-testid="stTabs"] div[role="tab"],
    .stTabs [role="tab"],
    .stTabs [data-baseweb="tab"] {{
        background-color: transparent !important;
        border: 1px solid transparent !important;
        border-radius: 4px 4px 0 0 !important;
        color: var(--text-muted) !important;
        font-size: 0.82rem !important;
        font-weight: 600 !important;
        text-transform: uppercase !important;
        letter-spacing: 0.04em !important;
        padding: 8px 14px !important;
        transition: all 0.15s ease !important;
    }}
    [data-testid="stTabs"] div[role="tab"] p,
    [data-testid="stTabs"] div[role="tab"] span,
    [data-testid="stTabs"] div[role="tab"] div,
    .stTabs [role="tab"] p,
    .stTabs [role="tab"] span,
    .stTabs [data-baseweb="tab"] p,
    .stTabs [data-baseweb="tab"] span {{
        color: var(--text-muted) !important;
    }}
    [data-testid="stTabs"] div[role="tab"]:hover,
    .stTabs [role="tab"]:hover {{
        background-color: var(--bg-elevated) !important;
        color: var(--text-primary) !important;
    }}
    [data-testid="stTabs"] div[role="tab"]:hover p,
    [data-testid="stTabs"] div[role="tab"]:hover span,
    [data-testid="stTabs"] div[role="tab"]:hover div,
    .stTabs [role="tab"]:hover p,
    .stTabs [role="tab"]:hover span {{
        color: var(--text-primary) !important;
    }}
    /* Active Tab */
    [data-testid="stTabs"] div[role="tab"][aria-selected="true"],
    .stTabs [role="tab"][aria-selected="true"],
    .stTabs [aria-selected="true"],
    .stTabs [data-baseweb="tab"][aria-selected="true"] {{
        background-color: var(--bg-elevated) !important;
        border-top: 1px solid var(--border-medium) !important;
        border-left: 1px solid var(--border-medium) !important;
        border-right: 1px solid var(--border-medium) !important;
        border-bottom: 2px solid var(--accent-cyan) !important;
        color: var(--accent-cyan) !important;
        font-weight: 700 !important;
    }}
    [data-testid="stTabs"] div[role="tab"][aria-selected="true"] p,
    [data-testid="stTabs"] div[role="tab"][aria-selected="true"] span,
    [data-testid="stTabs"] div[role="tab"][aria-selected="true"] div,
    .stTabs [role="tab"][aria-selected="true"] p,
    .stTabs [role="tab"][aria-selected="true"] span,
    .stTabs [aria-selected="true"] p,
    .stTabs [aria-selected="true"] span {{
        color: var(--accent-cyan) !important;
        font-weight: 700 !important;
    }}
    .react-aria-SelectionIndicator {{
        background-color: var(--accent-cyan) !important;
    }}
    [data-testid="stTabs"] div[role="tabpanel"],
    .stTabs [data-baseweb="tab-panel"] {{
        background-color: transparent !important;
        color: var(--text-primary) !important;
        padding-top: 14px !important;
    }}

    /* Streamlit Alert Callouts (st.info, st.warning, st.success, st.error) */
    [data-testid="stAlert"],
    .stAlert {{
        background-color: var(--bg-panel) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 6px !important;
        color: var(--text-primary) !important;
    }}
    [data-testid="stAlert"] div,
    [data-testid="stAlert"] p,
    [data-testid="stAlert"] span,
    .stAlert div,
    .stAlert p,
    .stAlert span {{
        color: var(--text-primary) !important;
    }}
    [data-testid="stAlert"] svg,
    .stAlert svg {{
        fill: var(--accent-cyan) !important;
    }}

    /* Data Tables & Standard Tables */
    [data-testid="stTable"],
    table {{
        background-color: var(--table-bg) !important;
        color: var(--text-primary) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 6px !important;
        width: 100% !important;
        border-collapse: collapse !important;
    }}
    table th, [data-testid="stTable"] th {{
        background-color: var(--table-header-bg) !important;
        color: var(--text-primary) !important;
        font-weight: 700 !important;
        font-size: 0.80rem !important;
        text-transform: uppercase !important;
        letter-spacing: 0.05em !important;
        border-bottom: 2px solid var(--border-medium) !important;
        padding: 8px 12px !important;
    }}
    table td, [data-testid="stTable"] td {{
        background-color: var(--table-bg) !important;
        color: var(--text-secondary) !important;
        border-bottom: 1px solid var(--border-subtle) !important;
        padding: 8px 12px !important;
        font-size: 0.85rem !important;
    }}
    table tr:hover td, [data-testid="stTable"] tr:hover td {{
        background-color: var(--bg-elevated) !important;
    }}

    /* =========================================================================
       NATIVE STREAMLIT & REACT-ARIA / BASEWEB CONTROLS (SYSTEM-WIDE)
       ========================================================================= */

    /* Input Labels, Captions, and Widget Titles */
    label[data-testid="stWidgetLabel"],
    [data-testid="stWidgetLabel"] p,
    [data-testid="stWidgetLabel"] span,
    .stTextInput label,
    .stTextInput label p,
    .stNumberInput label,
    .stNumberInput label p,
    .stTextArea label,
    .stTextArea label p,
    .stSelectbox label,
    .stSelectbox label p,
    .stMultiSelect label,
    .stMultiSelect label p,
    [data-testid="stSelectbox"] label,
    [data-testid="stSelectbox"] label p,
    [data-testid="stRadio"] label,
    [data-testid="stRadio"] label p,
    [data-testid="stCheckbox"] label,
    [data-testid="stCheckbox"] label p,
    [data-testid="stSlider"] label,
    [data-testid="stSlider"] label p {{
        color: var(--text-primary) !important;
        font-weight: 600 !important;
        font-size: 0.84rem !important;
    }}

    [data-testid="stCaptionContainer"],
    [data-testid="stCaptionContainer"] p,
    .stCaption,
    .stCaption p {{
        color: var(--text-muted) !important;
    }}

    /* Tooltip / Help Icons */
    [data-testid="stTooltipIcon"],
    [data-testid="stTooltipIcon"] svg,
    [data-testid="stTooltipIcon"] button svg {{
        color: var(--text-muted) !important;
        fill: var(--text-muted) !important;
    }}

    /* -------------------------------------------------------------------------
       1. BUTTONS (st.button, st.download_button, popovers, tooltip-wrapped)
       ------------------------------------------------------------------------- */
    /* Secondary / Default Buttons */
    button[data-testid="stBaseButton-secondary"],
    button[data-testid="baseButton-secondary"],
    button[kind="secondary"],
    .stButton button,
    .stDownloadButton button,
    .stPopover button,
    .stTooltipHoverTarget button,
    [data-testid="stTooltipHoverTarget"] button {{
        background-color: var(--bg-panel) !important;
        color: var(--text-primary) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 4px !important;
        font-weight: 600 !important;
        font-size: 0.82rem !important;
        padding: 6px 14px !important;
        transition: all 0.15s ease !important;
    }}

    button[data-testid="stBaseButton-secondary"]:hover,
    button[data-testid="baseButton-secondary"]:hover,
    button[kind="secondary"]:hover,
    .stButton button:hover,
    .stDownloadButton button:hover,
    .stPopover button:hover,
    .stTooltipHoverTarget button:hover {{
        background-color: var(--bg-elevated) !important;
        border-color: var(--accent-cyan) !important;
        color: var(--accent-cyan) !important;
        box-shadow: var(--glow-sm) !important;
    }}

    button[data-testid*="secondary"] p,
    button[data-testid*="secondary"] span,
    button[data-testid*="secondary"] div,
    button[data-testid="baseButton-secondary"] p,
    button[data-testid="baseButton-secondary"] span,
    button[kind="secondary"] p,
    button[kind="secondary"] span,
    .stButton button p,
    .stButton button span {{
        color: var(--text-primary) !important;
    }}

    button[data-testid*="secondary"]:hover p,
    button[data-testid*="secondary"]:hover span,
    button[data-testid="baseButton-secondary"]:hover p,
    button[data-testid="baseButton-secondary"]:hover span,
    button[kind="secondary"]:hover p,
    button[kind="secondary"]:hover span,
    .stButton button:hover p,
    .stButton button:hover span {{
        color: var(--accent-cyan) !important;
    }}

    /* Primary Buttons */
    button[data-testid="stBaseButton-primary"],
    button[data-testid="baseButton-primary"],
    button[kind="primary"],
    .stButton button[kind="primary"],
    .stButton > button[data-testid="baseButton-primary"] {{
        background-color: var(--accent-cyan) !important;
        color: var(--on-accent) !important;
        border: 1px solid var(--border-accent) !important;
        border-radius: 4px !important;
        font-weight: 700 !important;
        font-size: 0.82rem !important;
        padding: 6px 14px !important;
    }}

    button[data-testid="stBaseButton-primary"]:hover,
    button[data-testid="baseButton-primary"]:hover,
    button[kind="primary"]:hover {{
        background-color: var(--accent-cyan) !important;
        border-color: var(--accent-cyan) !important;
        box-shadow: var(--glow-md) !important;
        filter: brightness(1.06);
    }}

    button[data-testid*="primary"] p,
    button[data-testid*="primary"] span,
    button[data-testid*="primary"] div,
    button[kind="primary"] p,
    button[kind="primary"] span {{
        color: var(--on-accent) !important;
    }}

    /* -------------------------------------------------------------------------
       2. SELECTBOX & MULTISELECT (st.selectbox, st.multiselect)
       ------------------------------------------------------------------------- */
    /* Selectbox input field */
    [data-testid="stSelectbox"] div[data-rac=""][role="group"],
    [data-testid="stSelectbox"] div[role="group"],
    .react-aria-ComboBox div[role="group"],
    [data-testid="stSelectbox"] div[data-baseweb="select"] > div,
    div[data-baseweb="select"] > div,
    .stSelectbox div[data-baseweb="select"] > div,
    .stMultiSelect div[data-baseweb="select"] > div {{
        background-color: var(--bg-input) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 4px !important;
        color: var(--text-primary) !important;
        transition: border-color 0.15s ease !important;
    }}

    /* Selectbox focus ring */
    [data-testid="stSelectbox"] div[role="group"]:focus-within,
    [data-testid="stSelectbox"] div[data-rac=""]:focus-within,
    .react-aria-ComboBox div[role="group"]:focus-within,
    div[data-baseweb="select"] > div:focus-within {{
        border-color: var(--accent-cyan) !important;
        box-shadow: 0 0 0 1px var(--accent-cyan) !important;
    }}

    /* Selectbox inner elements */
    [data-testid="stSelectbox"] input,
    .react-aria-ComboBox input,
    div[data-baseweb="select"] input {{
        background-color: transparent !important;
        color: var(--text-primary) !important;
    }}

    [data-testid="stSelectbox"] span,
    .react-aria-ComboBox span,
    div[data-baseweb="select"] span {{
        color: var(--text-primary) !important;
    }}

    [data-testid="stSelectbox"] button,
    .react-aria-ComboBox button {{
        background-color: transparent !important;
        color: var(--text-muted) !important;
        border: none !important;
    }}

    [data-testid="stSelectbox"] svg,
    .react-aria-ComboBox svg,
    div[data-baseweb="select"] svg {{
        fill: var(--text-muted) !important;
        color: var(--text-muted) !important;
    }}

    /* Dropdown Menus and Popovers (Listbox & Options) */
    .react-aria-Popover,
    [data-rac=""][role="listbox"],
    div[role="listbox"],
    div[data-baseweb="popover"],
    div[data-baseweb="popover"] ul,
    div[data-baseweb="menu"] {{
        background-color: var(--bg-panel) !important;
        border: 1px solid var(--border-medium) !important;
        color: var(--text-primary) !important;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.3) !important;
        border-radius: 4px !important;
    }}

    [data-rac=""][role="option"],
    div[role="option"],
    li[role="option"],
    div[data-baseweb="menu"] li {{
        background-color: var(--bg-panel) !important;
        color: var(--text-primary) !important;
        padding: 8px 12px !important;
        cursor: pointer !important;
        transition: background-color 0.1s ease !important;
    }}

    [data-rac=""][role="option"] p,
    [data-rac=""][role="option"] span,
    div[role="option"] p,
    div[role="option"] span,
    div[data-baseweb="menu"] li p,
    div[data-baseweb="menu"] li span {{
        color: var(--text-primary) !important;
    }}

    [data-rac=""][role="option"]:hover,
    [data-rac=""][role="option"][data-focused="true"],
    [data-rac=""][role="option"][aria-selected="true"],
    div[role="option"]:hover,
    div[role="option"][aria-selected="true"],
    div[data-baseweb="menu"] li:hover {{
        background-color: var(--bg-elevated) !important;
        color: var(--accent-cyan) !important;
    }}

    [data-rac=""][role="option"]:hover p,
    [data-rac=""][role="option"]:hover span,
    [data-rac=""][role="option"][data-focused="true"] p,
    [data-rac=""][role="option"][data-focused="true"] span,
    [data-rac=""][role="option"][aria-selected="true"] p,
    [data-rac=""][role="option"][aria-selected="true"] span,
    div[role="option"]:hover p,
    div[role="option"]:hover span,
    div[data-baseweb="menu"] li:hover p,
    div[data-baseweb="menu"] li:hover span {{
        color: var(--accent-cyan) !important;
    }}

    /* MultiSelect Tags */
    div[data-baseweb="tag"],
    [data-testid="stMultiSelect"] span[data-baseweb="tag"] {{
        background-color: var(--bg-elevated) !important;
        color: var(--accent-cyan) !important;
        border: 1px solid var(--border-accent) !important;
        border-radius: 3px !important;
    }}

    div[data-baseweb="tag"] span,
    [data-testid="stMultiSelect"] span[data-baseweb="tag"] span {{
        color: var(--accent-cyan) !important;
    }}

    /* -------------------------------------------------------------------------
       3. TEXT INPUT, NUMBER INPUT, TEXT AREA
       ------------------------------------------------------------------------- */
    [data-testid="stTextInput"] input,
    [data-testid="stTextArea"] textarea,
    [data-testid="stNumberInput"] input,
    input[type="text"],
    input[type="password"],
    input[type="number"],
    textarea {{
        background-color: var(--bg-input) !important;
        border: 1px solid var(--border-medium) !important;
        color: var(--text-primary) !important;
        border-radius: 4px !important;
        transition: border-color 0.15s ease !important;
    }}

    [data-testid="stTextInput"] input:focus,
    [data-testid="stTextArea"] textarea:focus,
    [data-testid="stNumberInput"] input:focus,
    input[type="text"]:focus,
    input[type="password"]:focus,
    textarea:focus {{
        border-color: var(--accent-cyan) !important;
        box-shadow: 0 0 0 1px var(--accent-cyan) !important;
        outline: none !important;
    }}

    [data-testid="stTextInput"] div[data-baseweb="input"],
    [data-testid="stNumberInput"] div[data-baseweb="input"],
    [data-testid="stTextArea"] div[data-baseweb="textarea"] {{
        background-color: var(--bg-input) !important;
        border-color: var(--border-medium) !important;
    }}

    /* Number input +/- step buttons */
    [data-testid="stNumberInput"] button {{
        background-color: var(--bg-elevated) !important;
        color: var(--text-primary) !important;
        border: 1px solid var(--border-medium) !important;
        transition: all 0.15s ease !important;
    }}

    [data-testid="stNumberInput"] button:hover {{
        background-color: var(--bg-panel) !important;
        border-color: var(--accent-cyan) !important;
        color: var(--accent-cyan) !important;
    }}

    [data-testid="stNumberInput"] button svg {{
        fill: var(--text-primary) !important;
    }}

    /* Password visibility toggle button & container (API Key Eye Icon) */
    [data-testid="stTextInputRootElement"] {{
        background-color: var(--bg-input) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 4px !important;
    }}
    [data-testid="stTextInputRootElement"] input {{
        border: none !important;
        background-color: transparent !important;
    }}
    [data-testid="stTextInputRootElement"] input:focus {{
        box-shadow: none !important;
    }}
    [data-testid="stTextInputRootElement"]:focus-within {{
        border-color: var(--accent-cyan) !important;
        box-shadow: 0 0 0 1px var(--accent-cyan) !important;
    }}
    [data-testid="stTextInputRootElement"] > div,
    [data-testid="stTextInputRootElement"] button,
    [data-testid="stTextInput"] button,
    button[aria-label*="password" i],
    button[aria-label*="Password" i] {{
        background-color: var(--bg-input) !important;
        background: var(--bg-input) !important;
        border: none !important;
        box-shadow: none !important;
        color: var(--text-secondary) !important;
    }}
    [data-testid="stTextInputRootElement"] button [data-testid="stIconMaterial"],
    [data-testid="stTextInputRootElement"] button span,
    [data-testid="stTextInput"] button [data-testid="stIconMaterial"],
    [data-testid="stTextInput"] button span,
    [data-testid="stTextInput"] button svg,
    button[aria-label*="password" i] [data-testid="stIconMaterial"],
    button[aria-label*="password" i] span,
    button[aria-label*="password" i] svg {{
        color: var(--text-secondary) !important;
        fill: var(--text-secondary) !important;
    }}
    [data-testid="stTextInputRootElement"] button:hover [data-testid="stIconMaterial"],
    [data-testid="stTextInputRootElement"] button:hover span,
    button[aria-label*="password" i]:hover [data-testid="stIconMaterial"],
    button[aria-label*="password" i]:hover span {{
        color: var(--accent-cyan) !important;
        fill: var(--accent-cyan) !important;
    }}

    /* -------------------------------------------------------------------------
       4. EXPANDERS (st.expander)
       ------------------------------------------------------------------------- */
    [data-testid="stExpander"],
    .stExpander {{
        background-color: var(--bg-panel) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 6px !important;
        overflow: hidden !important;
        margin-bottom: 12px !important;
    }}

    [data-testid="stExpander"] details {{
        border: none !important;
        background-color: var(--bg-panel) !important;
    }}

    [data-testid="stExpander"] summary {{
        background-color: var(--bg-panel) !important;
        border-bottom: 1px solid var(--border-subtle) !important;
        color: var(--text-primary) !important;
        padding: 10px 14px !important;
        cursor: pointer !important;
        transition: background-color 0.15s ease !important;
    }}

    [data-testid="stExpander"] summary p,
    [data-testid="stExpander"] summary span,
    [data-testid="stExpander"] summary div {{
        color: var(--text-primary) !important;
        font-weight: 700 !important;
    }}

    [data-testid="stExpander"] summary:hover {{
        background-color: var(--bg-elevated) !important;
    }}

    [data-testid="stExpander"] summary:hover p,
    [data-testid="stExpander"] summary:hover span {{
        color: var(--accent-cyan) !important;
    }}

    [data-testid="stExpander"] summary svg {{
        fill: var(--text-muted) !important;
        color: var(--text-muted) !important;
    }}

    [data-testid="stExpander"] [data-testid="stExpanderDetails"] {{
        background-color: var(--bg-panel) !important;
        color: var(--text-primary) !important;
        padding: 14px !important;
    }}

    /* -------------------------------------------------------------------------
       5. RADIO CONTROLS (st.radio)
       ------------------------------------------------------------------------- */
    [data-testid="stRadio"] label,
    [data-testid="stRadio"] label p,
    [data-testid="stRadio"] label span {{
        color: var(--text-primary) !important;
        font-size: 0.85rem !important;
    }}

    /* Radio outer unselected circle */
    [data-testid="stRadio"] div[role="radiogroup"] > label > div:first-child,
    [data-testid="stRadio"] div[data-rac=""] div:first-child {{
        background-color: var(--bg-panel) !important;
        border: 1.5px solid var(--border-medium) !important;
    }}

    /* Radio outer selected circle */
    [data-testid="stRadio"] div[role="radiogroup"] > label[data-selected="true"] > div:first-child,
    [data-testid="stRadio"] div[data-rac=""][data-selected="true"] div:first-child {{
        border-color: var(--accent-cyan) !important;
        background-color: var(--bg-panel) !important;
    }}

    /* Radio inner dot */
    [data-testid="stRadio"] div[role="radiogroup"] > label[data-selected="true"] > div:first-child > div,
    [data-testid="stRadio"] div[data-rac=""][data-selected="true"] div:first-child > div {{
        background-color: var(--accent-cyan) !important;
    }}

    /* -------------------------------------------------------------------------
       6. CHECKBOX CONTROLS (st.checkbox)
       ------------------------------------------------------------------------- */
    [data-testid="stCheckbox"] label,
    [data-testid="stCheckbox"] label p,
    [data-testid="stCheckbox"] label span {{
        color: var(--text-primary) !important;
        font-size: 0.85rem !important;
    }}

    /* Unselected Checkbox */
    [data-testid="stCheckbox"] label > div:first-child,
    [data-testid="stCheckbox"] div[data-rac=""][data-selected="false"] div {{
        background-color: var(--bg-panel) !important;
        border: 1.5px solid var(--border-medium) !important;
        border-radius: 3px !important;
    }}

    /* Selected Checkbox */
    [data-testid="stCheckbox"][data-selected="true"] label > div:first-child,
    [data-testid="stCheckbox"] div[data-rac=""][data-selected="true"] div {{
        background-color: var(--accent-cyan) !important;
        border-color: var(--accent-cyan) !important;
    }}

    [data-testid="stCheckbox"] svg {{
        stroke: var(--on-accent) !important;
        fill: transparent !important;
    }}

    /* -------------------------------------------------------------------------
       7. SLIDER (st.slider)
       ------------------------------------------------------------------------- */
    [data-testid="stSlider"],
    [data-testid="stSlider"] div[role="group"],
    [data-testid="stSlider"] div[data-rac=""][data-orientation],
    [data-testid="stSlider"] div[data-orientation="horizontal"],
    [data-testid="stSlider"] div[data-orientation="horizontal"] > div,
    [data-testid="stSlider"] [data-testid="stSliderThumbValue"],
    [data-testid="stSlider"] [data-testid="stSliderTickBar"] {{
        background: transparent !important;
        background-color: transparent !important;
        border: none !important;
        box-shadow: none !important;
        outline: none !important;
    }}

    /* Slider track line */
    [data-testid="stSlider"] div[data-baseweb="slider"] div,
    [data-testid="stSlider"] [data-rac="track"],
    [data-testid="stSlider"] div[data-orientation="horizontal"] div[style*="touch-action"] > div:first-child,
    [data-testid="stSlider"] div[data-orientation="horizontal"] div[style*="position: relative"] > div:first-child {{
        background-color: var(--border-medium) !important;
        height: 6px !important;
        border-radius: 3px !important;
    }}

    /* Slider thumb */
    [data-testid="stSlider"] [role="slider"],
    [data-testid="stSlider"] div[data-rac=""][style*="translate"],
    [data-testid="stSlider"] [data-rac="thumb"] {{
        background-color: var(--accent-cyan) !important;
        border: 2px solid var(--bg-panel) !important;
        box-shadow: 0 0 6px rgba(0, 0, 0, 0.25) !important;
    }}

    [data-testid="stSlider"] input {{
        background: transparent !important;
        border: none !important;
    }}

    [data-testid="stSliderThumbValue"] p,
    [data-testid="stSliderTickBar"] p,
    [data-testid="stSlider"] span {{
        color: var(--text-muted) !important;
    }}

    /* -------------------------------------------------------------------------
       8. FILE UPLOADER (st.file_uploader)
       ------------------------------------------------------------------------- */
    [data-testid="stFileUploader"] section {{
        background-color: var(--bg-panel) !important;
        border: 1px dashed var(--border-medium) !important;
        color: var(--text-secondary) !important;
        border-radius: 6px !important;
    }}

    [data-testid="stFileUploader"] section p,
    [data-testid="stFileUploader"] section span {{
        color: var(--text-muted) !important;
    }}

    /* -------------------------------------------------------------------------
       9. POPOVERS (st.popover)
       ------------------------------------------------------------------------- */
    [data-testid="stPopoverBody"] {{
        background-color: var(--bg-panel) !important;
        border: 1px solid var(--border-medium) !important;
        color: var(--text-primary) !important;
        box-shadow: 0 6px 18px rgba(0, 0, 0, 0.3) !important;
        border-radius: 6px !important;
    }}

    /* -------------------------------------------------------------------------
       10. CHAT INPUT & FLOATING BOTTOM BAR (st.chat_input, st.chat_message)
       ------------------------------------------------------------------------- */
    [data-testid="stBottom"],
    [data-testid="stBottom"] > div,
    [data-testid="stBottomBlockContainer"] {{
        background-color: var(--bg-app) !important;
        background: var(--bg-app) !important;
    }}
    [data-testid="stChatInput"],
    [data-testid="stChatInput"] > div {{
        background-color: var(--bg-panel) !important;
        border: 1px solid var(--border-medium) !important;
        border-radius: 6px !important;
    }}
    [data-testid="stChatInputTextArea"] {{
        background-color: var(--bg-panel) !important;
        color: var(--text-primary) !important;
    }}
    [data-testid="stChatInputSubmitButton"] {{
        background-color: var(--accent-cyan) !important;
        color: var(--on-accent) !important;
    }}
    [data-testid="stChatInputSubmitButton"] svg {{
        fill: var(--on-accent) !important;
    }}

    /* Streamlit Chat Messages & AI Analyst Intro Text */
    [data-testid="stChatMessage"],
    .stChatMessage,
    [data-testid="stChatMessageContent"],
    [data-testid="stChatMessageContent"] p,
    [data-testid="stChatMessageContent"] [data-testid="stMarkdownContainer"],
    [data-testid="stChatMessageContent"] [data-testid="stMarkdownContainer"] p {{
        color: var(--text-primary) !important;
    }}
    [data-testid="stChatMessage"] {{
        background: transparent !important;
        background-color: transparent !important;
    }}

    /* Streamlit Dataframe Containers */
    [data-testid="stDataFrame"] {{
        background-color: var(--table-bg) !important;
        border: 1px solid var(--border-subtle) !important;
        border-radius: 6px;
        padding: 2px;
    }}
    {"[data-testid='stDataFrame'] canvas { filter: invert(0.92) hue-rotate(180deg) contrast(1.05) !important; }" if theme_mode == "light" else ""}

    /* Plotly SVG Typography Enforcements (axes + legends only; per-trace label colours are respected) */
    [data-testid="stPlotlyChart"] .xtick text,
    [data-testid="stPlotlyChart"] .ytick text,
    [data-testid="stPlotlyChart"] text.legendtext,
    .js-plotly-plot .plotly text.legendtext {{
        fill: var(--chart-text) !important;
    }}
    [data-testid="stPlotlyChart"] text.xtitle,
    [data-testid="stPlotlyChart"] text.ytitle,
    [data-testid="stPlotlyChart"] text.gtitle,
    .js-plotly-plot .plotly text.gtitle {{
        fill: var(--text-primary) !important;
        font-weight: 700 !important;
    }}
    [data-testid="stPlotlyChart"] text.annotation-text,
    .js-plotly-plot .plotly text.annotation-text {{
        fill: var(--text-primary) !important;
    }}

    /* Synthetic demonstration banner */
    .synthetic-banner {{
        background: var(--bg-panel) !important;
        border: 1px solid var(--border-subtle) !important;
        border-left: 3px solid var(--accent-magenta) !important;
        padding: 10px 16px;
        margin-bottom: 16px;
        font-size: 0.80rem;
        color: var(--text-secondary) !important;
        border-radius: 4px;
        line-height: 1.45;
    }}
    .synthetic-banner strong {{
        color: var(--accent-magenta) !important;
    }}
    {neon_layer_css(theme_mode)}
    </style>
    """
    return css


def neon_layer_css(theme_mode: str) -> str:
    """
    The "Neon Command" layer: atmosphere, typography, navigation, hero, panels, status system,
    AI-output blocks, focus rings and motion policy. Applied after the widget overrides so it
    takes precedence. Everything references CSS variables generated from app.ui.tokens.
    """
    light = theme_mode == "light"
    atmosphere = (
        "radial-gradient(1200px 600px at 8% -10%, rgb(var(--cyan-rgb) / 0.07), transparent 60%),"
        "radial-gradient(900px 600px at 105% 110%, rgb(var(--purple-rgb) / 0.06), transparent 60%)"
        if light else
        "radial-gradient(1100px 620px at 6% -12%, rgb(var(--cyan-rgb) / 0.13), transparent 62%),"
        "radial-gradient(900px 700px at 108% 112%, rgb(var(--purple-rgb) / 0.12), transparent 60%),"
        "radial-gradient(700px 400px at 60% 40%, rgb(var(--blue-rgb) / 0.04), transparent 70%)"
    )
    return f"""
    /* ===================== NEON COMMAND LAYER ===================== */
    .stApp {{
        background-color: var(--bg-app) !important;
        background-image: {atmosphere}, var(--backdrop-image) !important;
        background-size: auto, auto, auto, cover !important;
        background-attachment: fixed !important;
        font-family: var(--font-ui) !important;
        -webkit-font-smoothing: antialiased;
    }}
    .stApp h1, .stApp h2, .stApp h3, .stApp h4 {{
        font-family: var(--font-display) !important;
        letter-spacing: -0.01em;
        color: var(--text-primary) !important;
    }}
    .stApp p, .stApp li, .stApp label {{ font-family: var(--font-ui); }}
    code, pre, .telemetry-box, .evid-chip, .mono {{ font-family: var(--font-mono) !important; }}
    ::selection {{ background: rgb(var(--cyan-rgb) / 0.30); color: var(--text-primary); }}

    /* ---- Sidebar shell ---- */
    [data-testid="stSidebar"] {{
        background: linear-gradient(180deg, var(--bg-panel) 0%, var(--bg-app) 100%) !important;
        border-right: 1px solid var(--border-subtle) !important;
        box-shadow: {"none" if light else "inset -1px 0 0 rgb(var(--cyan-rgb) / 0.06)"};
    }}
    .brand {{ display: flex; gap: 12px; align-items: center; padding: 6px 4px 14px 4px;
        border-bottom: 1px solid var(--border-subtle); margin-bottom: 12px; }}
    .brand img {{ width: 42px; height: 42px; flex: 0 0 42px;
        filter: {"none" if light else "drop-shadow(0 0 8px rgb(var(--cyan-rgb) / 0.45))"}; }}
    .brand-name {{ font-family: var(--font-display); font-weight: 800; font-size: 1.02rem;
        letter-spacing: 0.06em; color: var(--text-primary); line-height: 1.1; }}
    .brand-tag {{ font-family: var(--font-mono); font-size: 0.64rem; letter-spacing: 0.16em;
        text-transform: uppercase; color: var(--accent-cyan); margin-top: 3px; }}
    .brand-env {{ display: inline-flex; align-items: center; gap: 6px; font-family: var(--font-mono);
        font-size: 0.62rem; letter-spacing: 0.08em; text-transform: uppercase; color: var(--text-dim); margin-top: 4px; }}
    .brand-env .dot {{ width: 6px; height: 6px; border-radius: 50%; background: var(--success-emerald);
        box-shadow: 0 0 6px rgb(var(--success-rgb) / 0.8); }}
    .sb-label {{ font-family: var(--font-mono); font-size: 0.64rem; font-weight: 700; color: var(--text-dim);
        letter-spacing: 0.16em; text-transform: uppercase; margin: 14px 2px 6px 2px; }}

    /* Sidebar navigation (st.radio rendered as a command menu) */
    [data-testid="stSidebar"] [data-testid="stRadio"] > label {{ display: none !important; }}
    [data-testid="stSidebar"] [data-testid="stElementContainer"]:has([data-testid="stRadio"]),
    [data-testid="stSidebar"] [data-testid="stRadio"],
    [data-testid="stSidebar"] [data-testid="stRadio"] > div {{ width: 100% !important; max-width: 100% !important; }}
    [data-testid="stSidebar"] [data-testid="stRadioGroup"] {{
        display: flex !important; flex-direction: column !important; align-items: stretch !important;
        gap: 2px !important; width: 100% !important;
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"] {{
        box-sizing: border-box; width: 100% !important; max-width: none !important; margin: 0 !important;
        padding: 7px 10px !important; border-radius: var(--radius-sm) !important;
        border: 1px solid transparent !important; border-left: 2px solid transparent !important;
        transition: background var(--motion-fast) var(--ease), border-color var(--motion-fast) var(--ease);
        cursor: pointer;
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"]:hover {{
        background: rgb(var(--cyan-rgb) / 0.06) !important; border-color: var(--border-subtle) !important;
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"][data-selected="true"],
    [data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:checked) {{
        background: linear-gradient(90deg, rgb(var(--cyan-rgb) / 0.16), rgb(var(--cyan-rgb) / 0.02)) !important;
        border-color: rgb(var(--cyan-rgb) / 0.35) !important;
        border-left: 2px solid var(--accent-cyan) !important;
        box-shadow: {"none" if light else "0 0 14px rgb(var(--cyan-rgb) / 0.10)"};
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"] p {{
        font-size: 0.80rem !important; font-weight: 600 !important; letter-spacing: 0.05em !important;
        color: var(--text-secondary) !important;
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"][data-selected="true"] p,
    [data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:checked) p {{
        color: var(--text-primary) !important; font-weight: 700 !important;
    }}
    /* Hide radio circles: the highlighted row (bar + label weight) is the affordance */
    [data-testid="stSidebar"] [data-testid="stRadioOption"] > div > div:first-child:not([data-testid]) {{
        display: none !important;
    }}
    [data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:focus-visible) {{
        outline: 2px solid var(--accent-cyan) !important; outline-offset: 1px;
    }}
    .scope-card {{ background: var(--bg-elevated); border: 1px solid var(--border-subtle);
        border-left: 3px solid var(--accent-cyan); border-radius: var(--radius-sm); padding: 9px 11px; margin-top: 6px; }}
    .scope-card.none {{ border-left-color: var(--border-medium); }}
    .scope-card .k {{ font-family: var(--font-mono); font-size: 0.62rem; letter-spacing: 0.14em;
        text-transform: uppercase; color: var(--accent-cyan); font-weight: 700; }}
    .scope-card.none .k {{ color: var(--text-dim); }}
    .scope-card .t {{ color: var(--text-primary); font-weight: 700; font-size: 0.82rem; margin-top: 2px;
        overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
    .scope-card .m {{ font-family: var(--font-mono); font-size: 0.66rem; color: var(--text-dim); margin-top: 3px; }}

    /* ---- Page header (command-header) ---- */
    .command-header {{
        position: relative; overflow: hidden !important;
        background: linear-gradient(100deg, rgb(var(--cyan-rgb) / {"0.07" if light else "0.10"}) 0%, var(--bg-panel) 38%, var(--bg-panel) 100%) !important;
        border: 1px solid var(--border-subtle) !important; border-left: 3px solid var(--accent-cyan) !important;
        border-radius: var(--radius-md) !important; box-shadow: var(--shadow-panel);
        padding: 16px 22px !important;
    }}
    .command-header::after {{ content: ""; position: absolute; left: 0; right: 0; bottom: 0; height: 1px;
        background: linear-gradient(90deg, var(--accent-cyan), rgb(var(--purple-rgb) / 0.6) 40%, transparent 80%); opacity: 0.7; }}
    .command-eyebrow {{ font-family: var(--font-mono); font-size: 0.64rem; letter-spacing: 0.18em;
        text-transform: uppercase; color: var(--accent-cyan); margin-bottom: 4px; }}
    .command-title {{ font-family: var(--font-display) !important; font-size: 1.42rem !important; letter-spacing: 0.02em !important; }}
    .command-subtitle {{ text-transform: none !important; letter-spacing: 0.01em !important; font-size: 0.84rem !important; color: var(--text-muted) !important; }}
    .scope-badge {{ font-family: var(--font-mono); border-radius: var(--radius-pill, 999px) !important;
        padding: 3px 10px !important; background: rgb(var(--cyan-rgb) / 0.08) !important; white-space: nowrap; }}

    /* ---- Hero ---- */
    .hero {{ position: relative; display: grid; grid-template-columns: minmax(0, 1.35fr) minmax(0, 1fr); gap: 18px;
        align-items: center; padding: 26px 30px; margin-bottom: 18px; border-radius: var(--radius-lg);
        border: 1px solid var(--border-subtle); overflow: hidden;
        background: linear-gradient(120deg, var(--header-grad-start) 0%, var(--header-grad-end) 100%);
        box-shadow: var(--shadow-panel); }}
    .hero::before {{ content: ""; position: absolute; inset: 0; pointer-events: none;
        background: radial-gradient(600px 260px at 0% 0%, rgb(var(--cyan-rgb) / {"0.10" if light else "0.18"}), transparent 70%); }}
    .hero-eyebrow {{ font-family: var(--font-mono); font-size: 0.68rem; letter-spacing: 0.2em; text-transform: uppercase; color: var(--accent-cyan); }}
    .hero-title {{ font-family: var(--font-display); font-size: 2.05rem; font-weight: 800; line-height: 1.1; color: var(--text-primary);
        margin: 8px 0 8px 0; letter-spacing: -0.015em; }}
    .hero-title .accent {{ background: linear-gradient(90deg, var(--accent-cyan), var(--accent-purple));
        -webkit-background-clip: text; background-clip: text; color: transparent; }}
    .hero-sub {{ color: var(--text-secondary); font-size: 0.95rem; line-height: 1.55; max-width: 62ch; }}
    .hero-flow {{ display: flex; flex-wrap: wrap; gap: 6px; margin-top: 14px; font-family: var(--font-mono); font-size: 0.66rem;
        letter-spacing: 0.1em; text-transform: uppercase; color: var(--text-dim); align-items: center; }}
    .hero-flow span.step {{ border: 1px solid var(--border-medium); border-radius: 999px; padding: 3px 9px; color: var(--text-secondary); background: var(--bg-panel); }}
    .hero-flow span.step.human {{ border-color: var(--success-emerald); color: var(--success-emerald); }}
    .hero-art {{ display: flex; justify-content: center; align-items: center; min-height: 180px; }}
    .hero-art img {{ width: 100%; max-width: 380px; height: auto; opacity: 1;
        filter: {"drop-shadow(0 10px 24px rgb(14 116 144 / 0.18))" if light else "drop-shadow(0 0 22px rgb(var(--cyan-rgb) / 0.25))"}; }}
    @media (max-width: 1100px) {{ .hero {{ grid-template-columns: 1fr; }} .hero-art {{ display: none; }} }}

    /* ---- Panels & KPI tiles ---- */
    .neo-panel {{ background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
        padding: 14px 16px; margin-bottom: 14px; box-shadow: var(--shadow-panel); }}
    .neo-panel.accent {{ border-top: 2px solid var(--accent-cyan); }}
    .neo-panel-title {{ font-family: var(--font-mono); font-size: 0.68rem; font-weight: 700; letter-spacing: 0.14em;
        text-transform: uppercase; color: var(--text-muted); margin-bottom: 10px; display: flex; justify-content: space-between; gap: 8px; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap: 12px; margin: 4px 0 16px 0; }}
    .kpi {{ position: relative; background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: var(--radius-md);
        padding: 13px 15px 12px 15px; overflow: hidden; box-shadow: var(--shadow-panel);
        transition: border-color var(--motion-base) var(--ease), box-shadow var(--motion-base) var(--ease); }}
    .kpi::before {{ content: ""; position: absolute; left: 0; top: 0; right: 0; height: 2px; background: var(--kpi-accent, var(--accent-cyan)); opacity: 0.9; }}
    .kpi:hover {{ border-color: rgb(var(--cyan-rgb) / 0.45); box-shadow: var(--glow-sm); }}
    .kpi-label {{ font-family: var(--font-mono); font-size: 0.64rem; font-weight: 700; letter-spacing: 0.14em; text-transform: uppercase; color: var(--text-muted); }}
    .kpi-value {{ font-family: var(--font-display); font-size: 1.85rem; font-weight: 800; color: var(--text-primary); line-height: 1.15; margin-top: 4px;
        text-shadow: {"none" if light else "0 0 18px rgb(var(--cyan-rgb) / 0.22)"}; font-variant-numeric: tabular-nums; }}
    .kpi-sub {{ font-size: 0.72rem; color: var(--text-dim); margin-top: 3px; line-height: 1.35; }}
    .kpi-head {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 6px; }}
    .kpi-kind {{ flex: 0 0 auto; font-family: var(--font-mono); font-size: 0.56rem; letter-spacing: 0.08em; white-space: nowrap;
        text-transform: uppercase; color: var(--text-dim); border: 1px solid var(--border-subtle); border-radius: 999px; padding: 1px 6px; }}
    .intel-metric-card, [data-testid="stMetric"] {{ border-radius: var(--radius-md) !important; box-shadow: var(--shadow-panel); }}
    .intel-panel {{ border-radius: var(--radius-md) !important; box-shadow: var(--shadow-panel); }}

    /* ---- Status system (icon + label + colour; never colour alone) ---- */
    .status {{ display: inline-flex; align-items: center; gap: 5px; font-family: var(--font-mono); font-size: 0.64rem; font-weight: 700;
        letter-spacing: 0.08em; text-transform: uppercase; padding: 2px 8px; border-radius: 999px; border: 1px solid currentColor; white-space: nowrap; }}
    .status .i {{ font-family: var(--font-ui); font-size: 0.78rem; line-height: 1; }}
    .status.validated, .status.success {{ color: var(--success-emerald); background: rgb(var(--success-rgb) / 0.10); }}
    .status.draft, .status.warning, .status.not_established {{ color: var(--accent-amber); background: rgb(var(--amber-rgb) / 0.10); border-style: dashed; }}
    .status.observed, .status.info {{ color: var(--accent-cyan); background: rgb(var(--cyan-rgb) / 0.10); }}
    .status.computed {{ color: var(--accent-blue); background: rgb(var(--blue-rgb) / 0.10); }}
    .status.interpreted {{ color: var(--accent-purple); background: rgb(var(--purple-rgb) / 0.10); }}
    .status.unsupported, .status.danger {{ color: var(--danger-crimson); background: rgb(var(--danger-rgb) / 0.10); border-width: 2px; }}
    .status.synthetic {{ color: var(--accent-magenta); background: rgb(var(--magenta-rgb) / 0.10); }}
    .status.inferred {{ color: var(--accent-purple); background: rgb(var(--purple-rgb) / 0.10); border-style: dashed; }}
    .status.heuristic {{ color: var(--accent-amber); background: rgb(var(--amber-rgb) / 0.10); border-style: dotted; }}
    .login-card {{ max-width: 460px; margin: 0 auto; }}
    .badge-validated, .badge-unvalidated, .badge-active {{ border-radius: 999px !important; font-family: var(--font-mono); }}
    .badge-validated {{ background: rgb(var(--success-rgb) / 0.12) !important; }}
    .badge-unvalidated {{ background: rgb(var(--amber-rgb) / 0.12) !important; border-style: dashed !important; }}
    .badge-active {{ background: rgb(var(--cyan-rgb) / 0.10) !important; }}
    .tax-observed {{ background: rgb(var(--cyan-rgb) / 0.12) !important; }}
    .tax-computed {{ background: rgb(var(--blue-rgb) / 0.12) !important; color: var(--accent-blue) !important; border-color: var(--accent-blue) !important; }}
    .tax-interpreted {{ background: rgb(var(--purple-rgb) / 0.12) !important; color: var(--accent-purple) !important; border-color: var(--accent-purple) !important; }}
    .tax-not-established {{ background: rgb(var(--amber-rgb) / 0.12) !important; color: var(--accent-amber) !important; border: 1px dashed var(--accent-amber) !important; }}
    .taxonomy-pill {{ border-radius: 999px !important; font-family: var(--font-mono); }}

    /* ---- Callouts ---- */
    .callout {{ display: flex; gap: 10px; align-items: flex-start; border: 1px solid var(--border-subtle); border-left: 3px solid var(--accent-cyan);
        background: var(--bg-panel); border-radius: var(--radius-sm); padding: 10px 14px; margin: 8px 0 12px 0; font-size: 0.84rem;
        color: var(--text-secondary); line-height: 1.5; }}
    .callout .i {{ font-size: 1rem; line-height: 1.3; }}
    .callout b {{ color: var(--text-primary); }}
    .callout.warning {{ border-left-color: var(--accent-amber); }}
    .callout.danger {{ border-left-color: var(--danger-crimson); }}
    .callout.success {{ border-left-color: var(--success-emerald); }}
    .callout.synthetic {{ border-left-color: var(--accent-magenta); }}

    /* ---- Evidence & AI output ---- */
    .evid-chip {{ border-radius: 999px !important; background: rgb(var(--cyan-rgb) / 0.08) !important; }}
    .evid-card {{ background: var(--bg-panel); border: 1px solid var(--border-subtle); border-left: 3px solid var(--accent-cyan);
        border-radius: var(--radius-sm); padding: 12px 14px; margin-bottom: 10px; }}
    .evid-card .excerpt {{ font-size: 0.88rem; color: var(--text-primary); line-height: 1.5; background: var(--bg-sunken);
        border: 1px solid var(--border-subtle); border-radius: var(--radius-xs); padding: 8px 12px; margin: 8px 0; }}
    .ai-block {{ position: relative; border: 1px solid rgb(var(--purple-rgb) / 0.35); border-radius: var(--radius-md);
        background: linear-gradient(180deg, rgb(var(--purple-rgb) / 0.06), var(--bg-panel) 40%); padding: 12px 14px; margin: 8px 0; }}
    .ai-block-head {{ display: flex; justify-content: space-between; gap: 10px; flex-wrap: wrap; font-family: var(--font-mono);
        font-size: 0.66rem; letter-spacing: 0.08em; text-transform: uppercase; color: var(--text-dim); margin-bottom: 8px; }}
    .ai-block-body {{ font-size: 0.86rem; color: var(--text-secondary); line-height: 1.55; white-space: pre-wrap; word-wrap: break-word; }}
    .ai-block-foot {{ border-top: 1px dashed var(--border-subtle); margin-top: 8px; padding-top: 6px; font-size: 0.72rem; color: var(--text-dim); }}

    /* ---- Empty states ---- */
    .empty {{ text-align: center; border: 1px dashed var(--border-medium); border-radius: var(--radius-md); padding: 26px 18px;
        background: var(--bg-panel); margin: 12px 0; }}
    .empty .i {{ font-size: 1.6rem; opacity: 0.85; }}
    .empty .t {{ font-family: var(--font-display); font-weight: 700; color: var(--text-primary); margin-top: 6px; }}
    .empty .m {{ font-size: 0.82rem; color: var(--text-dim); margin: 4px auto 0 auto; max-width: 56ch; line-height: 1.5; }}

    /* ---- Capability tiles ---- */
    .cap-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(210px, 1fr)); gap: 10px; }}
    .cap {{ background: var(--bg-panel); border: 1px solid var(--border-subtle); border-radius: var(--radius-md); padding: 12px 14px;
        transition: border-color var(--motion-base) var(--ease), transform var(--motion-base) var(--ease); }}
    .cap:hover {{ border-color: rgb(var(--cyan-rgb) / 0.5); box-shadow: var(--glow-sm); }}
    .cap .h {{ display: flex; align-items: center; gap: 8px; font-weight: 700; color: var(--text-primary); font-size: 0.88rem; }}
    .cap .d {{ font-size: 0.76rem; color: var(--text-dim); margin-top: 4px; line-height: 1.45; }}
    .cap .n {{ font-family: var(--font-mono); font-size: 0.62rem; color: var(--accent-cyan); letter-spacing: 0.1em; text-transform: uppercase; margin-top: 6px; }}

    /* ---- Containers, tabs, expanders, dataframes ---- */
    [data-testid="stVerticalBlockBorderWrapper"] {{ border-radius: var(--radius-md) !important; }}
    [data-testid="stExpander"] details {{ border-radius: var(--radius-md) !important; }}
    [data-testid="stDataFrame"] {{ border-radius: var(--radius-md) !important; }}
    .stTabs [role="tab"][aria-selected="true"], [data-testid="stTabs"] div[role="tab"][aria-selected="true"] {{
        box-shadow: inset 0 -2px 0 var(--accent-cyan), {"none" if light else "0 6px 14px -10px rgb(var(--cyan-rgb) / 0.8)"} !important;
    }}

    /* ---- Focus visibility (keyboard users) ---- */
    .stApp button:focus-visible, .stApp a:focus-visible, .stApp input:focus-visible, .stApp textarea:focus-visible,
    .stApp [role="tab"]:focus-visible, .stApp [role="radio"]:focus-visible, .stApp summary:focus-visible {{
        outline: 2px solid var(--accent-cyan) !important; outline-offset: 2px !important; box-shadow: var(--glow-sm) !important;
    }}
    a {{ color: var(--accent-cyan); text-underline-offset: 2px; }}

    /* ---- Responsive ---- */
    @media (max-width: 900px) {{
        .block-container {{ padding-left: 0.9rem !important; padding-right: 0.9rem !important; }}
        .command-header {{ flex-direction: column; align-items: flex-start !important; gap: 8px; }}
        .hero {{ padding: 18px; }} .hero-title {{ font-size: 1.55rem; }}
    }}

    /* ---- Motion & forced colours policy ---- */
    @media (prefers-reduced-motion: reduce) {{
        .stApp *, .stApp *::before, .stApp *::after {{ transition: none !important; animation: none !important; scroll-behavior: auto !important; }}
    }}
    @media (forced-colors: active) {{
        .kpi, .neo-panel, .hero, .command-header, .status, .evid-card, .ai-block {{ box-shadow: none !important; border: 1px solid CanvasText !important; }}
        .hero-title .accent {{ color: CanvasText; background: none; }}
    }}
    """
