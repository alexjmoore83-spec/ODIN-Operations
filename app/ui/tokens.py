"""
Design tokens — single source of truth for the "Neon Command" visual system.

Pure Python (no Streamlit import) so tokens can be unit-tested and reused by CSS generation,
Plotly templates, network-graph styling and map styling.

Accessibility notes (WCAG 2.1 contrast ratios computed against the stated surface):
  Dark  text_primary  #E8EEFF on #05070D ~17.6:1 | on panel #0A0F1E ~16.4:1
        text_secondary #C3CDE6 on panel ~12.0:1
        text_muted     #9AA8CC on panel ~ 8.0:1
        text_dim       #8391B5 on panel ~ 6.0:1  (>= 4.5 AA for small text)
        accent cyan    #22D3EE on panel ~11.0:1; buttons use dark ink #031018 on cyan (~11:1)
  Light text_primary  #0B1020 on #FFFFFF ~19:1 | text_dim #4E5B7A ~6.6:1
        accent cyan    #0E7490 on #FFFFFF ~5.4:1; white ink on #0E7490 ~5.4:1
Glow is only applied to borders, focus rings, active states and display numerals — never to
body text. Severity is always conveyed with icon + label + border pattern, never colour alone.
"""

from __future__ import annotations

from typing import Dict, List

# ---------------------------------------------------------------------------
# Scales shared by both modes
# ---------------------------------------------------------------------------

FONT_UI = '"Inter", "SF Pro Text", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "Helvetica Neue", sans-serif'
FONT_DISPLAY = '"Inter Tight", "SF Pro Display", -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif'
FONT_MONO = '"JetBrains Mono", "SF Mono", ui-monospace, SFMono-Regular, Menlo, Consolas, monospace'

RADIUS = {"xs": "3px", "sm": "6px", "md": "10px", "lg": "14px", "pill": "999px"}
SPACE = {str(i): f"{i * 4}px" for i in range(0, 13)}  # 4px grid: space-1 = 4px ... space-12 = 48px
MOTION = {"fast": "120ms", "base": "200ms", "slow": "320ms", "ease": "cubic-bezier(0.2, 0.7, 0.2, 1)"}

# ---------------------------------------------------------------------------
# Mode palettes. Keys used by legacy code (DARK_THEME / LIGHT_THEME) are preserved.
# ---------------------------------------------------------------------------

DARK: Dict[str, str] = {
    "name": "dark",
    # Surfaces (layered, cool midnight)
    "bg_app": "#05070D",
    "bg_panel": "#0A0F1E",
    "bg_elevated": "#0F172B",
    "bg_card": "#0A0F1E",
    "bg_input": "#080D1A",
    "bg_panel_alt": "#0C1426",
    "bg_sunken": "#04060B",
    # Lines
    "border_subtle": "#1C2744",
    "border_medium": "#2B3A63",
    "border_accent": "#22D3EE",
    "border_amber": "#FBBF24",
    # Ink
    "text_primary": "#E8EEFF",
    "text_secondary": "#C3CDE6",
    "text_muted": "#9AA8CC",
    "text_dim": "#8391B5",
    "on_accent": "#031018",
    # Accents
    "accent_cyan": "#22D3EE",
    "accent_blue": "#4F8CFF",
    "accent_teal": "#2DD4BF",
    "accent_purple": "#A78BFA",
    "accent_magenta": "#F472B6",
    "accent_amber": "#FBBF24",
    "success_emerald": "#34D399",
    "danger_crimson": "#FF5C7A",
    # RGB triplets for alpha compositing in CSS: rgb(var(--x-rgb) / .2)
    "accent_cyan_rgb": "34 211 238",
    "accent_blue_rgb": "79 140 255",
    "accent_purple_rgb": "167 139 250",
    "accent_magenta_rgb": "244 114 182",
    "accent_amber_rgb": "251 191 36",
    "success_rgb": "52 211 153",
    "danger_rgb": "255 92 122",
    # Data viz
    "chart_bg": "#0A0F1E",
    "chart_grid": "#1A2440",
    "chart_text": "#B4C0DD",
    "table_bg": "#0A0F1E",
    "table_header_bg": "#0F172B",
    # Hero / header gradient
    "header_grad_start": "#071225",
    "header_grad_end": "#0B0F24",
    # Map
    "map_land": "#0D1528",
    "map_ocean": "#05070D",
    "map_lake": "#06101F",
    "map_coast": "#1F3B5C",
    "map_country": "#243457",
}

LIGHT: Dict[str, str] = {
    "name": "light",
    "bg_app": "#F4F7FC",
    "bg_panel": "#FFFFFF",
    "bg_elevated": "#EEF3FB",
    "bg_card": "#FFFFFF",
    "bg_input": "#FFFFFF",
    "bg_panel_alt": "#F1F5FC",
    "bg_sunken": "#E9EEF7",
    "border_subtle": "#DCE3F0",
    "border_medium": "#C2CCE0",
    "border_accent": "#0E7490",
    "border_amber": "#A34B07",
    "text_primary": "#0B1020",
    "text_secondary": "#1F2A44",
    "text_muted": "#3A4766",
    "text_dim": "#4E5B7A",
    "on_accent": "#FFFFFF",
    "accent_cyan": "#0E7490",
    "accent_blue": "#1D4ED8",
    "accent_teal": "#0F766E",
    "accent_purple": "#6D28D9",
    "accent_magenta": "#BE185D",
    "accent_amber": "#A34B07",
    "success_emerald": "#047857",
    "danger_crimson": "#C81E4A",
    "accent_cyan_rgb": "14 116 144",
    "accent_blue_rgb": "29 78 216",
    "accent_purple_rgb": "109 40 217",
    "accent_magenta_rgb": "190 24 93",
    "accent_amber_rgb": "163 75 7",
    "success_rgb": "4 120 87",
    "danger_rgb": "200 30 74",
    "chart_bg": "#FFFFFF",
    "chart_grid": "#E3E9F4",
    "chart_text": "#1F2A44",
    "table_bg": "#FFFFFF",
    "table_header_bg": "#EEF3FB",
    "header_grad_start": "#FFFFFF",
    "header_grad_end": "#EEF3FB",
    "map_land": "#EEF2F8",
    "map_ocean": "#E6F1FA",
    "map_lake": "#DCEBF7",
    "map_coast": "#7C8DB0",
    "map_country": "#A9B6CF",
}

# Colour-blind-safe categorical palettes (Okabe–Ito family, tuned per surface).
CATEGORICAL: Dict[str, List[str]] = {
    "dark": ["#56B4E9", "#E69F00", "#2BC29B", "#F0E442", "#CC79A7", "#FF7A3D", "#8FB3FF", "#C9CED8"],
    "light": ["#0072B2", "#D55E00", "#009E73", "#B4588F", "#9A6F00", "#2F6F9F", "#6B4FBB", "#4A5568"],
}

# Perceptually ordered sequential scale for intensity (dark: deep blue -> neon cyan -> white-ish).
SEQUENTIAL: Dict[str, List[List]] = {
    "dark": [[0.0, "#16234A"], [0.35, "#1E5AA8"], [0.7, "#22D3EE"], [1.0, "#E6FCFF"]],
    "light": [[0.0, "#DCEBF7"], [0.4, "#56B4E9"], [0.75, "#0E7490"], [1.0, "#0B2F4A"]],
}

# Status semantics: (token key for colour, icon, label). Never rely on colour alone.
STATUS = {
    "validated": ("success_emerald", "✓", "HUMAN VALIDATED"),
    "draft": ("accent_amber", "◐", "REQUIRES VALIDATION"),
    "observed": ("accent_cyan", "◉", "OBSERVED"),
    "computed": ("accent_blue", "∑", "COMPUTED"),
    "interpreted": ("accent_purple", "◇", "INTERPRETED"),
    "not_established": ("accent_amber", "?", "NOT ESTABLISHED"),
    "unsupported": ("danger_crimson", "⚠", "UNSUPPORTED"),
    "synthetic": ("accent_magenta", "⧉", "SYNTHETIC DATA"),
    "inferred": ("accent_purple", "⇢", "INFERRED"),
    "heuristic": ("accent_amber", "≈", "HEURISTIC · UNVERIFIED"),
    "info": ("accent_cyan", "ℹ", "INFO"),
    "success": ("success_emerald", "✓", "OK"),
    "warning": ("accent_amber", "!", "WARNING"),
    "danger": ("danger_crimson", "✕", "ERROR"),
}


def palette(mode: str) -> Dict[str, str]:
    return LIGHT if str(mode).lower() == "light" else DARK


def categorical(mode: str) -> List[str]:
    return CATEGORICAL["light" if str(mode).lower() == "light" else "dark"]


def sequential(mode: str) -> List[List]:
    return SEQUENTIAL["light" if str(mode).lower() == "light" else "dark"]


# ---------------------------------------------------------------------------
# Contrast utilities (used by tests to keep the palette honest)
# ---------------------------------------------------------------------------

def _channel(c: float) -> float:
    c = c / 255.0
    return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(r) + 0.7152 * _channel(g) + 0.0722 * _channel(b)


def contrast_ratio(fg: str, bg: str) -> float:
    a, b = relative_luminance(fg), relative_luminance(bg)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)
