"""
Platform settings (administrators only).

Secrets policy: configured API keys are NEVER sent to the browser. Each provider shows only a
"configured / not configured" status; key inputs are always empty and only overwrite the
in-memory setting when an administrator types a new value (or explicitly clears it). Keys are
never echoed in messages or logs, and model discovery / connection tests run only on an explicit
click (no network calls on render).

Tabs: AI gateway · database telemetry · theme (living style guide from ``app.ui.tokens``) ·
architecture & live guardrail state.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlparse

import pandas as pd
import streamlit as st
from sqlalchemy.orm import Session

from app.ai.gateway import get_ai_gateway, reload_ai_gateway
from app.ai.gemini import GeminiProvider
from app.ai.nvidia import NvidiaProvider
from app.ai.openai_compatible import OpenAICompatibleProvider
from app.core.config import settings
from app.database.models import Document, Evidence, Investigation, Narrative, Source
from app.evidence.retrieval import get_vector_index
from app.ui import tokens as T
from app.ui.collection_widgets import HARD_MAX_NEW_DOCUMENTS
from app.ui.components import (
    clean_html,
    esc,
    kpi_html,
    render_callout,
    render_kpi_grid,
    render_section_header,
    render_workspace_header,
    status_badge_html,
)
from app.ui.context import get_ui_user
from app.ui.theme import get_theme_mode, set_theme_mode

_NONCE_KEY = "_settings_key_nonce"
_FLASH_KEY = "_settings_flash"
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}
_HEX_RE = re.compile(r"^#[0-9A-Fa-f]{6}$")


# ---------------------------------------------------------------------------
# Pure helpers (unit-tested)
# ---------------------------------------------------------------------------

def key_status(value: Any) -> str:
    """Never reveals any part of the key."""
    return "configured" if str(value or "").strip() else "not configured"


def validate_base_url(url: Any) -> Tuple[bool, str, str]:
    """(ok, message, host). https required unless the host is loopback; no embedded credentials."""
    raw = str(url or "").strip()
    try:
        parsed = urlparse(raw)
    except ValueError:
        return False, "Malformed URL.", ""
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or not host:
        return False, "Base URL must be an absolute http(s) URL.", host
    if parsed.username or parsed.password:
        return False, "Credentials embedded in the URL are not allowed.", host
    if parsed.scheme == "http" and host not in _LOCAL_HOSTS:
        return False, "https is required unless the host is localhost / 127.0.0.1 / ::1.", host
    return True, "", host


def redact(text: Any, secrets: Iterable[str]) -> str:
    out = str(text or "")
    for s in secrets:
        if s and len(s) >= 4:
            out = out.replace(s, "••••")
    try:
        from app.collection.policies import scrub_secrets

        out = scrub_secrets(out)
    except Exception:
        pass
    return out


def resolve_new_key(current: str, entered: str, clear: bool) -> Tuple[str, str]:
    """(value to store, change label). Empty input keeps the configured key."""
    if clear:
        return "", "cleared"
    if entered and entered.strip():
        return entered.strip(), "replaced"
    return current, "unchanged"


# ---------------------------------------------------------------------------
# Provider specification
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class ProviderSpec:
    key: str            # gateway provider key
    prefix: str         # settings attribute prefix
    label: str
    icon: str
    widget: str         # widget key prefix (kept from the previous UI)
    default_model: str
    default_base: str
    key_optional: bool
    factory: Callable[[str, str, float], Any]


def _openrouter_factory(base: str, key: str, timeout: float):
    return OpenAICompatibleProvider(
        base_url=base, api_key=key, timeout=timeout, provider_name="OpenRouter",
        extra_headers={"X-Title": "ODIN Operations"},
    )


PROVIDERS: Tuple[ProviderSpec, ...] = (
    ProviderSpec("gemini", "GEMINI", "Google Gemini API", "🌐", "cfg_gem", "gemini-2.5-flash",
                 "https://generativelanguage.googleapis.com/v1beta", False,
                 lambda b, k, t: GeminiProvider(api_key=k, base_url=b, timeout=t)),
    ProviderSpec("openrouter", "OPENROUTER", "OpenRouter API", "🌐", "cfg_or", "meta-llama/llama-3.1-8b-instruct",
                 "https://openrouter.ai/api/v1", False, _openrouter_factory),
    ProviderSpec("ollama_cloud", "OLLAMA_CLOUD", "Ollama Cloud / Remote Ollama", "🦙", "cfg_ol", "llama3:latest",
                 "https://api.ollama.com/v1", True,
                 lambda b, k, t: OpenAICompatibleProvider(base_url=b, api_key=k, timeout=t, provider_name="Ollama Cloud", provider_key="ollama_cloud")),
    ProviderSpec("openai_compatible", "OPENAI_COMPAT", "Generic OpenAI-Compatible (vLLM / Groq / LiteLLM)", "🔌", "cfg_gen", "default",
                 "http://127.0.0.1:11434/v1", True,
                 lambda b, k, t: OpenAICompatibleProvider(base_url=b, api_key=k, timeout=t, provider_name="Generic OpenAI-Compatible", provider_key="openai_compatible")),
    ProviderSpec("nvidia", "NVIDIA", "NVIDIA NIM / API", "🟢", "cfg_nv", "nvidia/nemotron-3-super-120b-a12b",
                 "https://integrate.api.nvidia.com/v1", False,
                 lambda b, k, t: NvidiaProvider(api_key=k, base_url=b, timeout=t)),
)


def _s(spec: ProviderSpec, field: str, default: Any = None) -> Any:
    return getattr(settings, f"{spec.prefix}_{field}", default)


def _all_configured_secrets() -> List[str]:
    return [str(_s(p, "API_KEY", "") or "") for p in PROVIDERS]


def _model_label(m: Dict[str, Any]) -> str:
    mid = str(m.get("id"))
    disp = m.get("display_name") or m.get("name") or mid
    bits: List[str] = []

    def k(v: Any) -> Optional[str]:
        try:
            return f"{int(v) // 1000}k"
        except (TypeError, ValueError):
            return None

    if k(m.get("input_token_limit")):
        bits.append(f"{k(m.get('input_token_limit'))} in")
    if k(m.get("output_token_limit")):
        bits.append(f"{k(m.get('output_token_limit'))} out")
    if k(m.get("context_length")):
        bits.append(f"{k(m.get('context_length'))} ctx")
    if m.get("parameter_size"):
        bits.append(str(m["parameter_size"]))
    if m.get("is_free"):
        bits.append("FREE")
    if m.get("pricing_summary") and m.get("pricing_summary") != "Pricing N/A":
        bits.append(str(m["pricing_summary"]))
    if m.get("is_nemotron"):
        bits.append("NEMOTRON")
    base = disp if disp == mid else f"{disp} ({mid})"
    return base + (" • " + " • ".join(bits) if bits else "")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def render_settings_view(session: Session):
    from app.auth.rbac import is_admin

    user = get_ui_user()
    if bool(getattr(settings, "AUTH_ENABLED", True)) and not is_admin(user):
        render_workspace_header("Platform Settings", "Administrator access required.", "ACCESS CONTROLLED")
        render_callout(
            "Platform settings and AI provider credentials are restricted to administrators. No configuration is shown.",
            kind="danger",
            title="Access denied.",
        )
        return

    render_workspace_header(
        title="Platform Settings",
        subtitle="AI gateway, database telemetry, design system and live guardrail state.",
        badge="ADMINISTRATION",
        eyebrow="Administrator console",
    )
    flash = st.session_state.get(_FLASH_KEY)
    if flash:
        st.session_state[_FLASH_KEY] = None
        render_callout(flash.get("message", ""), kind=flash.get("kind", "success"), title=flash.get("title"))

    tab_ai, tab_db, tab_theme, tab_about = st.tabs([
        "🤖 AI Provider Gateway",
        "📊 Database & Telemetry",
        "🎨 Design System",
        "🛡️ Architecture & Guardrails",
    ])
    with tab_ai:
        _render_ai_tab()
    with tab_db:
        _render_db_tab(session)
    with tab_theme:
        _render_theme_tab()
    with tab_about:
        _render_about_tab()


# ---------------------------------------------------------------------------
# Tab 1 — AI gateway
# ---------------------------------------------------------------------------

def _render_ai_tab() -> None:
    render_section_header(
        "Multi-provider AI gateway",
        "Core analytics run without AI. When no external provider is configured or reachable, the offline MockProvider answers.",
    )
    nonce = int(st.session_state.get(_NONCE_KEY, 0))

    modes = ["fallback", "automatic", "specific"]
    prov_keys = ["mock"] + [p.key for p in PROVIDERS]
    c1, c2 = st.columns([1, 1])
    with c1:
        routing_mode = st.selectbox(
            "Routing policy", modes,
            index=modes.index(settings.AI_ROUTING_MODE) if settings.AI_ROUTING_MODE in modes else 0,
            help="Fallback: try enabled providers by priority. Automatic: highest-priority configured provider. Specific: one provider.",
        )
    with c2:
        specific_provider = st.selectbox(
            "Designated provider (specific mode)", prov_keys,
            index=prov_keys.index(settings.AI_ACTIVE_PROVIDER) if settings.AI_ACTIVE_PROVIDER in prov_keys else 0,
        )

    render_callout(
        "Stored API keys are never displayed or sent to your browser. Leave a key field empty to keep the configured key; "
        "type a new value to replace it. Changes apply to this server process's memory only (not written to .env).",
        kind="info",
        title="Credential handling.",
    )

    collected: Dict[str, Dict[str, Any]] = {}
    for spec in PROVIDERS:
        collected[spec.key] = _render_provider_section(spec, nonce)

    with st.expander("🛡️ Mock Provider (offline baseline)", expanded=False):
        st.markdown(
            "- **Status:** always available, no network\n"
            "- **Priority:** `99` (last-resort fallback)\n"
            "- **Behaviour:** deterministic, evidence-grounded template synthesis — useful for demos and tests, "
            "not a substitute for analyst judgement."
        )

    if st.button("💾 Apply AI configuration", type="primary", key="btn_apply_ai_cfg"):
        _apply_configuration(routing_mode, specific_provider, collected, nonce)


def _render_provider_section(spec: ProviderSpec, nonce: int) -> Dict[str, Any]:
    configured_key = str(_s(spec, "API_KEY", "") or "")
    enabled_now = bool(_s(spec, "ENABLED", False))
    status = key_status(configured_key)
    with st.expander(f"{spec.icon} {spec.label} — key {status}", expanded=False):
        badges = [
            status_badge_html("success" if configured_key else ("info" if spec.key_optional else "not_established"),
                              f"API key {status}" + (" (optional)" if spec.key_optional and not configured_key else "")),
            status_badge_html("info" if enabled_now else "draft", "enabled" if enabled_now else "disabled"),
        ]
        st.markdown(clean_html(f'<div style="display:flex; gap:6px; flex-wrap:wrap; margin-bottom:8px;">{"".join(badges)}</div>'),
                    unsafe_allow_html=True)
        c_en, c_pr = st.columns([1, 1])
        with c_en:
            enabled = st.checkbox(f"Enable {spec.label.split(' (')[0]}", value=enabled_now, key=f"{spec.widget}_en")
        with c_pr:
            priority = st.number_input("Priority (lower = first)", value=int(_s(spec, "PRIORITY", 50)), min_value=1, max_value=98, key=f"{spec.widget}_prio")
        c_b, c_t = st.columns([2, 1])
        with c_b:
            base = st.text_input("Base URL", value=str(_s(spec, "BASE_URL", spec.default_base) or ""), key=f"{spec.widget}_base")
        with c_t:
            timeout = st.number_input("Timeout (s)", value=float(_s(spec, "TIMEOUT", 30.0)), min_value=5.0, max_value=120.0, key=f"{spec.widget}_to")

        ok, msg, host = validate_base_url(base)
        default_host = (urlparse(spec.default_base).hostname or "").lower()
        if not ok:
            render_callout(msg, kind="danger", title="Invalid base URL.")
        elif host != default_host:
            render_callout(
                f"Requests — including this provider's API key — will be sent to '{host}', not the default host '{default_host}'. "
                "Only point this at an endpoint you control or trust.",
                kind="warning",
                title="Non-default host.",
            )
        else:
            st.caption(f"🔑 Requests, including the API key, are sent to {host}.")

        c_k, c_clr = st.columns([3, 1])
        with c_k:
            new_key = st.text_input(
                f"New API key{' (optional)' if spec.key_optional else ''}",
                value="",
                type="password",
                placeholder="Configured — leave blank to keep" if configured_key else "Not configured — paste a key to set",
                key=f"{spec.widget}_key_{nonce}",
                help="The stored key is never shown. A value typed here replaces it when you apply or test.",
            )
        with c_clr:
            clear_key = st.checkbox("Clear stored key", value=False, key=f"{spec.widget}_clear_{nonce}", disabled=not configured_key)

        model = _render_model_selection(spec, base, timeout, new_key or configured_key, ok)

        st.caption("Testing applies this provider's URL, timeout, model and any newly typed key to the running gateway.")
        if st.button(f"Test {spec.label.split(' (')[0].split(' /')[0]} connection", key=f"btn_test_{spec.key}"):
            if not ok:
                st.error(f"Not tested: {msg}")
            else:
                key_val, _ = resolve_new_key(configured_key, new_key, clear_key)
                setattr(settings, f"{spec.prefix}_API_KEY", key_val)
                setattr(settings, f"{spec.prefix}_MODEL", model)
                setattr(settings, f"{spec.prefix}_BASE_URL", base.strip())
                setattr(settings, f"{spec.prefix}_TIMEOUT", float(timeout))
                reload_ai_gateway()
                res = get_ai_gateway().test_provider(spec.key)
                secrets = [new_key, configured_key]
                line = (f"model `{redact(res.get('model', model), secrets)}` · {res.get('latency_ms')} ms · "
                        f"{redact(res.get('message', ''), secrets)}")
                if res.get("success"):
                    st.success(f"Connected — {line}")
                else:
                    st.error(f"Connection failed — {line}")

    return {
        "enabled": enabled, "priority": int(priority), "base": base.strip(), "timeout": float(timeout),
        "new_key": new_key, "clear": clear_key, "model": model, "base_ok": ok, "base_msg": msg,
    }


def _render_model_selection(spec: ProviderSpec, base: str, timeout: float, effective_key: str, base_ok: bool) -> str:
    st.markdown("##### Model selection")
    cache_key = f"{spec.key}_models_cache"
    current = str(_s(spec, "MODEL", "") or spec.default_model)
    if spec.key == "gemini" and current.startswith("models/"):
        current = current[7:]
    selected = current

    c_status, c_btn = st.columns([3, 1])
    with c_btn:
        refresh = st.button("🔄 Discover models", key=f"btn_{spec.widget.split('_', 1)[1]}_refresh_models",
                            disabled=not base_ok, help="Calls the provider's model-list endpoint (network).")
    if refresh and base_ok:
        try:
            res = spec.factory(base.strip(), effective_key, float(timeout)).list_models()
        except Exception as exc:  # noqa: BLE001
            res = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        st.session_state[cache_key] = res

    cached = st.session_state.get(cache_key)
    if cached and cached.get("success") and cached.get("models"):
        models = cached["models"]
        ids = [str(m["id"]) for m in models]
        labels = {str(m["id"]): _model_label(m) for m in models}
        with c_status:
            st.caption(f"✅ {len(ids)} model(s) discovered (session cache).")
        if current in ids:
            options, idx = ids, ids.index(current)
        else:
            st.warning(f"Configured model `{current}` is not in the discovered catalog ({len(ids)} models); it is kept until you change it.")
            labels[current] = f"⚠️ {current} (not listed)"
            options, idx = [current] + ids, 0
        selected = st.selectbox(f"{spec.label.split(' (')[0]} model", options=options, index=idx,
                                format_func=lambda x: labels.get(x, x), key=f"{spec.widget}_select_model")
    elif cached and cached.get("success"):
        st.info("Endpoint returned 0 models. Enter the model ID manually.")
        selected = st.text_input("Model ID", value=current, key=f"{spec.widget}_model_empty_entry")
    elif cached:
        st.warning(f"Model discovery failed: {redact(cached.get('error', 'unknown error'), _all_configured_secrets())}")
        selected = st.text_input("Model ID", value=current, key=f"{spec.widget}_model_manual_entry")
    else:
        with c_status:
            st.caption("No network call is made until you click Discover models.")
        selected = st.text_input("Model ID", value=current, key=f"{spec.widget}_model_default_entry")

    with st.expander("Manual model ID override", expanded=False):
        override = st.text_input("Exact model ID (overrides the selector)", value="", key=f"{spec.widget}_manual_override_field")
        if override.strip():
            selected = override.strip()
            st.caption(f"Using manual override `{selected}`.")
    return selected


def _apply_configuration(routing_mode: str, specific_provider: str, collected: Dict[str, Dict[str, Any]], nonce: int) -> None:
    invalid = [(spec.label, collected[spec.key]["base_msg"]) for spec in PROVIDERS if not collected[spec.key]["base_ok"]]
    if invalid:
        for label, msg in invalid:
            st.error(f"Not applied — {label}: {msg}")
        return
    settings.AI_ROUTING_MODE = routing_mode
    settings.AI_ACTIVE_PROVIDER = specific_provider
    changes: List[str] = []
    for spec in PROVIDERS:
        vals = collected[spec.key]
        setattr(settings, f"{spec.prefix}_ENABLED", bool(vals["enabled"]))
        setattr(settings, f"{spec.prefix}_PRIORITY", int(vals["priority"]))
        setattr(settings, f"{spec.prefix}_MODEL", vals["model"])
        setattr(settings, f"{spec.prefix}_BASE_URL", vals["base"])
        setattr(settings, f"{spec.prefix}_TIMEOUT", float(vals["timeout"]))
        current = str(_s(spec, "API_KEY", "") or "")
        new_val, change = resolve_new_key(current, vals["new_key"], vals["clear"])
        if change != "unchanged":
            setattr(settings, f"{spec.prefix}_API_KEY", new_val)
            changes.append(f"{spec.label.split(' (')[0]} key {change}")
    reload_ai_gateway()
    st.session_state.pop("last_ai_telemetry", None)
    st.session_state[_NONCE_KEY] = nonce + 1  # clears every key input on the next render
    st.session_state[_FLASH_KEY] = {
        "kind": "success",
        "title": "AI gateway configuration applied.",
        "message": ("Routing policy refreshed. " + ("; ".join(changes) + "." if changes else "No API keys changed.")),
    }
    st.rerun()


# ---------------------------------------------------------------------------
# Tab 2 — database telemetry
# ---------------------------------------------------------------------------

def _render_db_tab(session: Session) -> None:
    render_section_header("Database telemetry", "Row counts from primary tables (live COUNT queries, all investigations).")
    render_kpi_grid([
        kpi_html("Documents", f"{session.query(Document).count():,}", "canonical documents", kind="DB count"),
        kpi_html("Narratives", f"{session.query(Narrative).count():,}", "computed clusters", kind="DB count", accent="var(--accent-purple)"),
        kpi_html("Evidence tokens", f"{session.query(Evidence).count():,}", "minted EVID records", kind="DB count", accent="var(--accent-teal)"),
        kpi_html("Sources", f"{session.query(Source).count():,}", "registered publishers/feeds", kind="DB count", accent="var(--accent-amber)"),
        kpi_html("Investigations", f"{session.query(Investigation).count():,}", "case workspaces", kind="DB count", accent="var(--success-emerald)"),
    ])

    render_section_header("Semantic retrieval index", "In-memory vector index for this server process (rebuilt on demand, lost on restart).")
    vindex = get_vector_index()
    n_chunks = len(vindex.chunks)
    st.markdown(
        clean_html(f"""
        <div class="telemetry-box">
            STATUS {status_badge_html('success', 'in-memory · built') if n_chunks else status_badge_html('not_established', 'empty in this process')}
            · CHUNKS <strong>{esc(n_chunks)}</strong> · DIMENSION <strong>{esc(vindex.dimension)}</strong>
        </div>
        """),
        unsafe_allow_html=True,
    )
    if st.button("🔄 Rebuild in-memory vector index (max 2,500 documents)", key="btn_rebuild_vindex"):
        with st.spinner("Re-indexing documents in memory…"):
            count = vindex.build_from_database(session, max_documents=2500)
        st.success(f"Vector index rebuilt with {count} chunks.")


# ---------------------------------------------------------------------------
# Tab 3 — design system (living style guide)
# ---------------------------------------------------------------------------

_SURFACE_TOKENS = ("bg_app", "bg_panel", "bg_elevated", "bg_panel_alt", "bg_sunken", "border_subtle", "border_medium")
_INK_TOKENS = ("text_primary", "text_secondary", "text_muted", "text_dim")
_ACCENT_TOKENS = ("accent_cyan", "accent_blue", "accent_teal", "accent_purple", "accent_magenta", "accent_amber", "success_emerald", "danger_crimson")


def contrast_rows(mode: str) -> List[Dict[str, Any]]:
    """Contrast ratios (tokens.contrast_ratio) for ink/accent tokens on the main surfaces."""
    pal = T.palette(mode)
    rows = []
    pairs = [(fg, bg) for fg in _INK_TOKENS + _ACCENT_TOKENS for bg in ("bg_app", "bg_panel", "bg_elevated")]
    pairs.append(("on_accent", "accent_cyan"))
    for fg, bg in pairs:
        f, b = pal.get(fg), pal.get(bg)
        if not (f and b and _HEX_RE.match(f) and _HEX_RE.match(b)):
            continue
        ratio = T.contrast_ratio(f, b)
        rows.append({
            "Mode": mode, "Foreground": f"--{fg.replace('_', '-')}", "Background": f"--{bg.replace('_', '-')}",
            "FG": f, "BG": b, "Ratio": round(ratio, 2),
            "AA text (≥4.5)": "pass" if ratio >= 4.5 else "fail",
            "AA large / UI (≥3)": "pass" if ratio >= 3.0 else "fail",
        })
    return rows


def _swatches_html(pal: Dict[str, str], keys: Iterable[str]) -> str:
    cells = []
    for k in keys:
        v = pal.get(k, "")
        if not _HEX_RE.match(str(v)):
            continue
        cells.append(
            f'<div style="display:flex; flex-direction:column; gap:4px; min-width:110px;">'
            f'<div style="height:34px; border-radius: var(--radius-sm); border:1px solid var(--border-medium); background:{v};"></div>'
            f'<div class="mono" style="font-size:0.66rem; color: var(--text-secondary);">--{esc(k.replace("_", "-"))}</div>'
            f'<div class="mono" style="font-size:0.64rem; color: var(--text-dim);">{esc(v)}</div></div>'
        )
    return f'<div style="display:flex; flex-wrap:wrap; gap:10px; margin:6px 0 14px 0;">{"".join(cells)}</div>'


def _render_theme_tab() -> None:
    render_section_header("Interface mode", "Dark (command centre) and light (briefing) modes share one token source: app/ui/tokens.py.")
    curr_mode = get_theme_mode()
    choice = st.radio("Interface mode", ["🌙 Dark", "☀️ Light"], index=0 if curr_mode == "dark" else 1,
                      horizontal=True, label_visibility="collapsed", key="settings_theme_radio")
    selected = "dark" if "Dark" in choice else "light"
    if selected != curr_mode:
        set_theme_mode(selected)
        st.rerun()

    pal = T.palette(curr_mode)
    render_section_header(f"Palette · {curr_mode} mode", "Rendered directly from the token values (no copies).")
    st.markdown(clean_html(_swatches_html(pal, _SURFACE_TOKENS + _INK_TOKENS + _ACCENT_TOKENS)), unsafe_allow_html=True)

    render_section_header("Status semantics", "Icon + label + colour — never colour alone.")
    st.markdown(
        clean_html('<div style="display:flex; gap:6px; flex-wrap:wrap;">' + "".join(status_badge_html(k) for k in T.STATUS) + "</div>"),
        unsafe_allow_html=True,
    )

    render_section_header("Data-visualisation palettes", "Categorical (colour-blind-safe) and sequential scale; contrast vs chart background.")
    cat = T.categorical(curr_mode)
    chart_bg = pal.get("chart_bg", pal.get("bg_panel"))
    cat_cells = "".join(
        f'<div style="min-width:86px;"><div style="height:26px; border-radius: var(--radius-sm); background:{c};"></div>'
        f'<div class="mono" style="font-size:0.64rem; color: var(--text-dim);">{esc(c)} · {T.contrast_ratio(c, chart_bg):.1f}:1</div></div>'
        for c in cat if _HEX_RE.match(c)
    )
    stops = ", ".join(f"{s[1]} {int(float(s[0]) * 100)}%" for s in T.sequential(curr_mode) if _HEX_RE.match(str(s[1])))
    st.markdown(
        clean_html(
            f'<div style="display:flex; flex-wrap:wrap; gap:8px;">{cat_cells}</div>'
            f'<div style="height:18px; border-radius: var(--radius-sm); margin:10px 0 4px 0; background: linear-gradient(90deg, {stops});"></div>'
            f'<div class="mono" style="font-size:0.64rem; color: var(--text-dim);">Sequential intensity scale (replaces Viridis)</div>'
        ),
        unsafe_allow_html=True,
    )

    render_section_header("Contrast audit (WCAG 2.1)", "Computed live with tokens.contrast_ratio for both modes.")
    rows = contrast_rows("dark") + contrast_rows("light")
    df = pd.DataFrame(rows)
    fails = df[df["AA text (≥4.5)"] == "fail"] if not df.empty else df
    render_kpi_grid([
        kpi_html("Pairs checked", len(df), "ink & accents × surfaces", kind="computed"),
        kpi_html("Pass AA text", int((df["AA text (≥4.5)"] == "pass").sum()) if not df.empty else 0, kind="computed", accent="var(--success-emerald)"),
        kpi_html("Below 4.5:1", len(fails), "use only for large text / graphics", kind="computed", accent="var(--accent-amber)"),
    ])
    st.dataframe(df, width="stretch", hide_index=True, key="settings_contrast_table")

    render_section_header("Type, radius & motion scales")
    st.dataframe(pd.DataFrame(
        [{"Token": "font-ui", "Value": T.FONT_UI}, {"Token": "font-display", "Value": T.FONT_DISPLAY}, {"Token": "font-mono", "Value": T.FONT_MONO}]
        + [{"Token": f"radius-{k}", "Value": v} for k, v in T.RADIUS.items()]
        + [{"Token": f"motion-{k}", "Value": v} for k, v in T.MOTION.items()]
    ), width="stretch", hide_index=True, key="settings_scale_table")


# ---------------------------------------------------------------------------
# Tab 4 — architecture & guardrails
# ---------------------------------------------------------------------------

def _render_about_tab() -> None:
    render_section_header("Live guardrail state", "Read from the running configuration.")
    ks = bool(getattr(settings, "COLLECTION_KILL_SWITCH", False))
    auth = bool(getattr(settings, "AUTH_ENABLED", True))
    render_kpi_grid([
        kpi_html("Collection kill switch", "ENGAGED" if ks else "released", "settings.COLLECTION_KILL_SWITCH", kind="config",
                 accent="var(--danger-crimson)" if ks else "var(--success-emerald)"),
        kpi_html("Sign-in", "required" if auth else "open access", "settings.AUTH_ENABLED", kind="config",
                 accent="var(--success-emerald)"),
        kpi_html("Environment", getattr(settings, "APP_ENV", "n/a"), f"v{getattr(settings, 'APP_VERSION', '?')}", kind="config"),
        kpi_html("AI routing", settings.AI_ROUTING_MODE, f"designated: {settings.AI_ACTIVE_PROVIDER}", kind="config", accent="var(--accent-purple)"),
        kpi_html("Collection hard limit", HARD_MAX_NEW_DOCUMENTS, "new canonical docs per run (service-enforced)", kind="policy", accent="var(--accent-amber)"),
    ])
    st.dataframe(pd.DataFrame([
        {"Provider": p.label, "Enabled": bool(_s(p, "ENABLED", False)), "API key": key_status(_s(p, "API_KEY", "")),
         "Base URL host": urlparse(str(_s(p, "BASE_URL", "") or "")).hostname or "n/a", "Model": str(_s(p, "MODEL", "") or "")}
        for p in PROVIDERS
    ]), width="stretch", hide_index=True, key="settings_provider_state_table")

    render_section_header("System architecture & data boundaries")
    st.markdown(
        clean_html(f"""
        <div class="neo-panel accent">
            <div style="font-size:0.86rem; color: var(--text-secondary); line-height:1.6;">
                <p><b>Platform:</b> ODIN Operations · OSINT Analytics Workstation · v{esc(getattr(settings, 'APP_VERSION', '?'))}</p>
                <p><b>AI pipeline:</b> deterministic context builder → multi-provider gateway → synthesis → citation firewall (citations checked against case evidence).</p>
                <p><b>Workflow:</b> <code>DATA → COMPUTATION → EVIDENCE → AI SYNTHESIS → HUMAN VALIDATION → REPORTING</code></p>
                <p><b>Language standard:</b> neutral behavioural description; no automated attribution, no labelling of individuals as adversaries or bots.</p>
                <p><b>Data boundaries:</b> public sources and clearly labelled synthetic demonstration data only; no restricted or non-public personal data.</p>
            </div>
        </div>
        """),
        unsafe_allow_html=True,
    )
