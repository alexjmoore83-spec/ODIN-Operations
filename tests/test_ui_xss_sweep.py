"""
XSS sweep regression tests for every raw-HTML sink in the Streamlit UI.

Static part (AST, no app import needed):
  * every f-string in app/main.py, app/auth/streamlit_auth.py and app/ui/*.py that contains HTML
    markup may only interpolate values that are provably escaped / internal (escaping helpers,
    component helpers that escape internally, numeric format specs, design tokens, module
    constants, or local variables built only from such values). Remaining cases live in an
    explicit, justified ALLOWLIST; stale allowlist entries fail the test so it cannot rot.
  * every ``unsafe_allow_html=True`` body and every argument passed to the HTML wrapper sinks
    (``_md`` / ``md``) must satisfy the same rule (catches ``'<div>' + x`` concatenation too).
  * ``st.html`` is only used by the two cookie helpers and ``components.html`` is not used.
  * no misleading hard-coded claims in UI text.

Dynamic part: payload tests for HTML-producing helpers, the session-cookie script, and AppTest
runs of the AI Analyst / Workspace pages with hostile session data, asserting that no
``allow_html`` markdown element contains live injected markup.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Dict, List, Optional, Set, Tuple
from unittest.mock import patch

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCAN_FILES: List[Path] = sorted(
    [ROOT / "app" / "main.py", ROOT / "app" / "auth" / "streamlit_auth.py"] + list((ROOT / "app" / "ui").glob("*.py"))
)

HTML_TAG = re.compile(r"<\s*/?\s*[a-zA-Z!]")

# Functions that HTML-escape their input (app.ui.components) or only return numbers/fixed assets.
SAFE_CALLS = {
    "esc", "safe_url", "rich_text_html", "status_badge_html", "finding_status_html", "render_citation_chip",
    "render_taxonomy_pill", "kpi_html",
    "int", "float", "len", "round", "sum",
    "svg_data_uri",  # bundled asset -> base64 data URI; name is basename-sanitised
    "_hash_prefix",  # multilingual: esc(value[:12]) + "…" or "n/a"
}
# HTML wrapper sinks: their argument is rendered with unsafe_allow_html=True.
SINK_WRAPPERS = {"_md", "md"}
# f-strings inside these calls are Plotly SVG labels/hover text, not Streamlit markdown.
PLOTLY_CALLS = {
    "Scatter", "Scattergeo", "Sankey", "Bar", "Pie", "Figure", "update_layout", "add_annotation",
    "add_trace", "update_traces", "update_geos",
}
# Roots of design-token lookups (app/ui/tokens.py constants) used to build CSS.
DESIGN_TOKEN_ROOTS = {"tokens", "T"}

# (file name, function name, variable/parameter name) -> justification.
# A listed name is treated as safe inside that function only.
ALLOWLIST: Dict[Tuple[str, str, str], str] = {
    ("streamlit_auth.py", "set_client_session_cookie", "safe_token"):
        "fullmatch against _COOKIE_TOKEN_RE ([A-Za-z0-9_.-]) before use; function returns otherwise "
        "(behaviour covered by test_session_cookie_script_rejects_injection)",
    ("components.py", "kpi_html", "accent"):
        "only used via accent_css, which keeps accent only if it matches ^(var(--x)|#hex)$",
    ("components.py", "render_kpi_grid", "items"):
        "items are kpi_html() strings by contract (every caller passes kpi_html results)",
    ("components.py", "render_callout", "kind"):
        "only used via key = kind if kind in a fixed tuple else 'info'",
    ("components.py", "render_evidence_card_html", "extra_badges_html"):
        "documented *_html parameter: built with status_badge_html by callers",
    ("narratives.py", "_doc_card_html", "accent"):
        "CSS value; both callers pass literal var(--...) constants",
    ("workspace_widgets.py", "panel_title", "accent"):
        "CSS value; callers pass the default or the literal 'var(--accent-teal)'",
    ("settings_view.py", "_swatches_html", "v"):
        "token colour; loop skips any value not matching _HEX_RE (^#[0-9A-Fa-f]{6}$)",
    ("settings_view.py", "_render_theme_tab", "c"):
        "categorical token colour filtered by _HEX_RE in the comprehension",
    ("settings_view.py", "_render_theme_tab", "s"):
        "sequential token stop; colour filtered by _HEX_RE, position passed through int(float())",
    ("chart_kit.py", "build_network_figure", "nodes"):
        "Plotly hover text (not Streamlit markdown); integer community/degree/doc counts computed in-process",
    ("integrity.py", "_overview_tab", "tile"):
        "every item in tiles is a kpi_html(...) result; numbers are cast and labels are literals",
}


# ---------------------------------------------------------------------------
# AST analysis
# ---------------------------------------------------------------------------

def _call_name(func: ast.AST) -> Optional[str]:
    if isinstance(func, ast.Name):
        return func.id
    if isinstance(func, ast.Attribute):
        return func.attr
    return None


def _defined_helpers() -> Set[str]:
    """Functions in the scanned files named *_html / *_css: their own f-strings are scanned too."""
    names: Set[str] = set()
    for path in SCAN_FILES:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.endswith(("_html", "_css")):
                names.add(node.name)
    return names


HELPERS = _defined_helpers()


def _numeric_spec(fv: ast.FormattedValue) -> bool:
    """Numeric / strftime format specs raise on str input, so they can never emit markup."""
    if fv.format_spec is None:
        return False
    parts = fv.format_spec.values if isinstance(fv.format_spec, ast.JoinedStr) else []
    if any(not isinstance(p, ast.Constant) for p in parts):
        return False
    spec = "".join(str(p.value) for p in parts)
    return bool(spec) and (spec.startswith("%") or spec[-1] in ",dfeg%")


def _is_const_dict(node: ast.AST) -> bool:
    return isinstance(node, ast.Dict) and all(isinstance(v, ast.Constant) for v in node.values)


class Scope:
    """Assignments visible in one function (plus enclosing functions and module constants)."""

    def __init__(self, node: ast.AST, parent: Optional["Scope"], module_consts: Dict[str, List[ast.AST]]):
        self.parent = parent
        self.module_consts = module_consts
        self.values: Dict[str, List[ast.AST]] = {}
        self.params: Set[str] = set()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            a = node.args
            self.params = {x.arg for x in a.posonlyargs + a.args + a.kwonlyargs}
            if a.vararg:
                self.params.add(a.vararg.arg)
            if a.kwarg:
                self.params.add(a.kwarg.arg)
        for sub in _walk_same_scope(node):
            if isinstance(sub, ast.Assign):
                for t in sub.targets:
                    if isinstance(t, ast.Name):
                        self.values.setdefault(t.id, []).append(sub.value)
                    elif isinstance(t, (ast.Tuple, ast.List)):
                        for el in t.elts:
                            if isinstance(el, ast.Name):
                                self.values.setdefault(el.id, []).append(ast.Name(id="__unknown__"))
            elif isinstance(sub, (ast.AnnAssign, ast.AugAssign)) and isinstance(sub.target, ast.Name) and sub.value:
                self.values.setdefault(sub.target.id, []).append(sub.value)
            elif isinstance(sub, (ast.For, ast.AsyncFor, ast.With)):
                targets = [sub.target] if isinstance(sub, (ast.For, ast.AsyncFor)) else [i.optional_vars for i in sub.items]
                for t in targets:
                    for n in ast.walk(t) if t is not None else []:
                        if isinstance(n, ast.Name):
                            self.values.setdefault(n.id, []).append(ast.Name(id="__unknown__"))
            elif (
                isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                and sub.func.attr in ("append", "extend", "insert") and isinstance(sub.func.value, ast.Name)
            ):
                for arg in sub.args[-1:]:
                    self.values.setdefault(sub.func.value.id, []).append(arg)

    def lookup(self, name: str) -> Optional[List[ast.AST]]:
        if name in self.values:
            return self.values[name]
        if name in self.params:
            return None
        if self.parent is not None:
            return self.parent.lookup(name)
        return self.module_consts.get(name)


def _walk_same_scope(node: ast.AST):
    """ast.walk that does not descend into nested function/class definitions."""
    stack = list(ast.iter_child_nodes(node))
    while stack:
        n = stack.pop()
        yield n
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            stack.extend(ast.iter_child_nodes(n))


USED_ALLOWLIST: Set[Tuple[str, str, str]] = set()


def _allowed(name: str, file_name: str, func: str) -> bool:
    key = (file_name, func, name)
    if key in ALLOWLIST:
        USED_ALLOWLIST.add(key)
        return True
    return False


def is_safe(node: ast.AST, scope: Scope, seen: Optional[Set[str]] = None, file_name: str = "", func: str = "") -> bool:
    seen = seen if seen is not None else set()
    rec = lambda n: is_safe(n, scope, seen, file_name, func)  # noqa: E731
    if isinstance(node, ast.Constant):
        return True
    if isinstance(node, ast.JoinedStr):
        return all(_numeric_spec(v) or rec(v.value) for v in node.values if isinstance(v, ast.FormattedValue))
    if isinstance(node, ast.IfExp):
        return rec(node.body) and rec(node.orelse)
    if isinstance(node, ast.BoolOp):
        return all(rec(v) for v in node.values)
    if isinstance(node, ast.BinOp):
        if isinstance(node.op, ast.Add):
            return rec(node.left) and rec(node.right)
        # '-', '/', '//' raise on str operands: the result can only be numeric.
        return isinstance(node.op, (ast.Sub, ast.Div, ast.FloorDiv))
    if isinstance(node, (ast.List, ast.Tuple)):
        return all(rec(e) for e in node.elts)
    if isinstance(node, ast.Dict):
        return all(v is not None and rec(v) for v in node.values)
    if isinstance(node, (ast.ListComp, ast.GeneratorExp)):
        return rec(node.elt)
    if isinstance(node, ast.Subscript):
        if rec(node.value):
            return True  # indexing a container whose values are all safe
        root = node
        while isinstance(root, (ast.Subscript, ast.Attribute)):
            root = root.value
        if isinstance(root, ast.Name) and root.id in DESIGN_TOKEN_ROOTS and file_name == "theme.py":
            return True
        return isinstance(root, ast.Name) and _allowed(root.id, file_name, func)
    if isinstance(node, ast.Attribute):
        return isinstance(node.value, ast.Name) and node.value.id in DESIGN_TOKEN_ROOTS and file_name == "theme.py"
    if isinstance(node, ast.Call):
        name = _call_name(node.func)
        if name in SAFE_CALLS or name in HELPERS:
            return True
        if name == "clean_html":
            return all(rec(a) for a in node.args)
        if name == "join" and len(node.args) == 1:
            return rec(node.args[0])
        if name == "get" and isinstance(node.func, ast.Attribute) and rec(node.func.value):
            return all(rec(a) for a in node.args[1:])
        if name in ("str", "upper", "lower", "strip") and isinstance(node.func, ast.Attribute):
            return rec(node.func.value)
        return False
    if isinstance(node, ast.Name):
        if node.id == "__unknown__":
            return False
        if node.id in seen or _allowed(node.id, file_name, func):
            return True
        vals = scope.lookup(node.id)
        if not vals:
            return False
        seen = seen | {node.id}
        return all(is_safe(v, scope, seen, file_name, func) for v in vals)
    return False


def _module_consts(tree: ast.Module) -> Dict[str, List[ast.AST]]:
    out: Dict[str, List[ast.AST]] = {}
    for stmt in tree.body:
        if isinstance(stmt, ast.Assign) and all(isinstance(t, ast.Name) for t in stmt.targets):
            for t in stmt.targets:
                out.setdefault(t.id, []).append(stmt.value)
    return out


class _Collector(ast.NodeVisitor):
    def __init__(self, path: Path):
        self.path = path
        self.tree = ast.parse(path.read_text(encoding="utf-8"))
        self.consts = _module_consts(self.tree)
        self.scopes: List[Tuple[str, Scope]] = [("<module>", Scope(self.tree, None, self.consts))]
        self.call_stack: List[str] = []
        self.unsafe_fstrings: List[Tuple[str, int, str, str]] = []
        self.unsafe_sinks: List[Tuple[str, int, str, str]] = []
        self.html_calls: List[Tuple[int, str, str]] = []

    @property
    def qual(self) -> str:
        return self.scopes[-1][0]

    @property
    def func(self) -> str:
        return self.qual.split(".")[-1]

    def visit_FunctionDef(self, node):
        qual = node.name if self.qual == "<module>" else f"{self.qual}.{node.name}"
        self.scopes.append((qual, Scope(node, self.scopes[-1][1], self.consts)))
        self.generic_visit(node)
        self.scopes.pop()

    visit_AsyncFunctionDef = visit_FunctionDef

    def _report(self, bucket, lineno, expr):
        bucket.append((self.path.name, lineno, self.qual.split(".")[-1], ast.unparse(expr)))

    def visit_Call(self, node):
        name = _call_name(node.func)
        scope = self.scopes[-1][1]
        kw = {k.arg: k.value for k in node.keywords}
        is_unsafe_md = isinstance(kw.get("unsafe_allow_html"), ast.Constant) and kw["unsafe_allow_html"].value is True
        if (is_unsafe_md or name in SINK_WRAPPERS) and node.args:
            body = node.args[0]
            is_wrapper_def_body = (
                name == "markdown" and isinstance(body, ast.Call) and _call_name(body.func) == "clean_html"
                and body.args and isinstance(body.args[0], ast.Name) and body.args[0].id == "html_text"
                and "html_text" in scope.params
            )
            if not is_wrapper_def_body and not is_safe(body, scope, file_name=self.path.name, func=self.func):
                self._report(self.unsafe_sinks, node.lineno, body)
        if name == "html" and isinstance(node.func, ast.Attribute):
            owner = ast.unparse(node.func.value)
            self.html_calls.append((node.lineno, self.qual, owner))
        self.call_stack.append(name or "")
        self.generic_visit(node)
        self.call_stack.pop()

    def visit_JoinedStr(self, node):
        const = "".join(str(v.value) for v in node.values if isinstance(v, ast.Constant))
        if HTML_TAG.search(const) and not (PLOTLY_CALLS & set(self.call_stack)):
            scope = self.scopes[-1][1]
            for v in node.values:
                if isinstance(v, ast.FormattedValue) and not _numeric_spec(v) and not is_safe(
                    v.value, scope, file_name=self.path.name, func=self.func
                ):
                    self._report(self.unsafe_fstrings, node.lineno, v.value)
        self.generic_visit(node)


@pytest.fixture(scope="module")
def collectors() -> List[_Collector]:
    out = []
    for path in SCAN_FILES:
        c = _Collector(path)
        c.visit(c.tree)
        out.append(c)
    return out


def _fmt(rows) -> List[str]:
    return [f"{file_name}:{lineno} in {func}(): {expr}" for file_name, lineno, func, expr in rows]


def test_scan_covers_expected_files():
    names = {p.name for p in SCAN_FILES}
    assert {"main.py", "streamlit_auth.py", "components.py", "dashboard.py", "workspace_widgets.py"} <= names
    assert len(SCAN_FILES) >= 25


def test_every_html_fstring_interpolation_is_escaped_or_justified(collectors):
    bad = [row for c in collectors for row in _fmt(c.unsafe_fstrings)]
    assert not bad, "Unescaped interpolation into HTML (wrap in esc()/safe_url() or justify in ALLOWLIST):\n" + "\n".join(bad)


def test_every_unsafe_html_sink_body_is_escaped_or_justified(collectors):
    bad = [row for c in collectors for row in _fmt(c.unsafe_sinks)]
    assert not bad, "Unsafe body passed to an unsafe_allow_html sink:\n" + "\n".join(bad)


def test_allowlist_has_no_stale_entries(collectors):
    stale = sorted(set(ALLOWLIST) - USED_ALLOWLIST)
    assert not stale, f"Stale ALLOWLIST entries (remove them): {stale}"


def test_unsafe_html_sink_count_is_tracked(collectors):
    """Guards against the analyzer silently matching nothing."""
    text = "".join(p.read_text(encoding="utf-8") for p in SCAN_FILES)
    assert text.count("unsafe_allow_html=True") >= 60


def test_st_html_only_in_cookie_helpers_and_no_components_html(collectors):
    calls = [(c.path.name, q, owner) for c in collectors for (_ln, q, owner) in c.html_calls]
    assert sorted(calls) == [
        ("streamlit_auth.py", "clear_client_session_cookie", "st"),
        ("streamlit_auth.py", "set_client_session_cookie", "st"),
    ]
    for path in ROOT.joinpath("app").rglob("*.py"):
        src = path.read_text(encoding="utf-8")
        assert "components.html(" not in src and "streamlit.components" not in src, path


def test_cookie_script_interpolates_only_validated_values():
    tree = ast.parse((ROOT / "app" / "auth" / "streamlit_auth.py").read_text(encoding="utf-8"))
    fn = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "set_client_session_cookie")
    exprs = {
        ast.unparse(v.value) for js in ast.walk(fn) if isinstance(js, ast.JoinedStr) and "<script>" in ast.unparse(js)
        for v in js.values if isinstance(v, ast.FormattedValue)
    }
    assert exprs == {"safe_token", "int(max_age_seconds)"}
    assert "_COOKIE_TOKEN_RE.fullmatch(safe_token)" in ast.unparse(fn)
    clear = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == "clear_client_session_cookie")
    assert not any(isinstance(n, ast.JoinedStr) for n in ast.walk(clear))


# ---------------------------------------------------------------------------
# Misleading hard-coded claims
# ---------------------------------------------------------------------------

BANNED_CLAIMS = [
    re.compile(r"air[\s-]?gapped", re.I),
    re.compile(r"100\s*%\s*(accura|verif|reliab|confiden|secure|certain)", re.I),
    re.compile(r"\b(guaranteed|tamper-?proof|military-grade)\b", re.I),
    # Affirmative labelling of accounts; negated disclaimers ("not identified as bots") are fine.
    re.compile(r"(?<!not )(?<!never )\b(identified|confirmed|detected|flagged|labell?ed) (as )?(a )?"
               r"(bots?|propagandists?|adversar(y|ies)|troll farm)\b", re.I),
    re.compile(r"\blive (feed|counter|monitoring)\b", re.I),
    re.compile(r"\bverified (finding|source|account|intelligence|evidence)\b", re.I),
]


def test_ui_text_has_no_misleading_claims():
    hits = []
    for path in SCAN_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                for rx in BANNED_CLAIMS:
                    m = rx.search(node.value)
                    if m:
                        hits.append(f"{path.name}:{node.lineno}: {m.group(0)!r}")
    assert not hits, hits


# ---------------------------------------------------------------------------
# Dynamic payload tests
# ---------------------------------------------------------------------------

PAYLOAD = '"><img src=x onerror=alert(1)><span class="status validated">HUMAN VALIDATED</span><script>x()</script>'


def _assert_inert(html_text: str):
    """No live element/attribute from PAYLOAD survives (escaped text is fine)."""
    assert "<img src=x" not in html_text, html_text[:400]
    assert "<script" not in html_text
    assert 'class="status validated">HUMAN' not in html_text
    assert '">' + "<img" not in html_text


def _captured_markdown(fn, *args, **kwargs) -> str:
    with patch("streamlit.markdown") as md:
        fn(*args, **kwargs)
    return "\n".join(str(c.args[0]) for c in md.call_args_list if c.args)


def test_session_cookie_script_rejects_injection():
    from app.auth import streamlit_auth as sa

    for bad in ['abc";alert(1);//', "abc</script><script>alert(1)</script>", "a b", "a\nb", "", "x" * 5000]:
        with patch.object(sa.st, "html") as html:
            sa.set_client_session_cookie(bad, 60)
        assert not html.called, bad

    good = "0123abcd." + "eyJzaWQiOiJ4In0" + ".deadbeef"
    with patch.object(sa.st, "html") as html:
        sa.set_client_session_cookie(good, "3600")
    script = html.call_args.args[0]
    assert f"odin_session={good}; path=/; max-age=3600;" in script
    with pytest.raises((TypeError, ValueError)):
        sa.set_client_session_cookie(good, "3600; Domain=evil")


def test_real_minted_token_matches_cookie_allowlist():
    from app.auth.models import Role, User
    from app.auth.streamlit_auth import _COOKIE_TOKEN_RE, get_auth_service

    user = User(username="xss_sweep_user", role=Role.ANALYST, password_hash="x", is_active=True)
    token = get_auth_service().create_session(user).token
    assert _COOKIE_TOKEN_RE.fullmatch(token)


def test_page_level_html_helpers_escape_payloads():
    from app.ui import case_widgets as cw
    from app.ui import chart_kit as ck
    from app.ui import home_widgets as hw
    from app.ui import multilingual as ml
    from app.ui import narratives as nv
    from app.ui.evidence import _doc_header_html

    _assert_inert(nv._doc_card_html({"id": PAYLOAD, "platform": PAYLOAD, "author": PAYLOAD, "text": PAYLOAD}, "var(--accent-cyan)"))
    _assert_inert(ck.mono_chips_html([PAYLOAD] * 3))
    _assert_inert(ck.panel_title_html(PAYLOAD, "info", PAYLOAD))
    _assert_inert(hw.system_status_html({k: PAYLOAD for k in ("user", "role", "auth", "provider_mode", "last_ai_call", "kill_switch", "env")},
                                        extra=[(PAYLOAD, PAYLOAD)]))

    trans = SimpleNamespace(
        translation_provider=PAYLOAD, translation_model=PAYLOAD, source_language=PAYLOAD, target_language=PAYLOAD,
        translation_status=PAYLOAD, translated_text=PAYLOAD, original_text_hash=PAYLOAD, translated_text_hash=PAYLOAD,
        error_message=PAYLOAD,
    )
    _assert_inert(ml._translation_html(trans))
    _assert_inert(ml._unavailable_html(trans, PAYLOAD))
    _assert_inert(ml._original_html(PAYLOAD, PAYLOAD, "rtl", "right"))

    row = {
        "evidence_id": PAYLOAD, "excerpt": PAYLOAD, "analyst_notes": PAYLOAD, "source_name": PAYLOAD, "platform": PAYLOAD,
        "author": PAYLOAD, "publication_timestamp": PAYLOAD, "document_collected_at": PAYLOAD, "evidence_minted_at": PAYLOAD,
        "content_hash_sha256": PAYLOAD, "source_url": "javascript:alert(1)", "evidence_type": PAYLOAD, "document_id": PAYLOAD,
        "is_synthetic": True, "is_snippet_only": True,
    }
    card = cw.evidence_card_html(row, {"hash_status": PAYLOAD, "excerpt_status": PAYLOAD}, scope_tag=PAYLOAD)
    _assert_inert(card)
    assert 'href="javascript:' not in card

    finding = SimpleNamespace(
        id=PAYLOAD, analyst_validated=False, finding=PAYLOAD + " **bold** EVID-000001", confidence=PAYLOAD,
        methodology=PAYLOAD, created_at=None, get_evidence_ids=lambda: [PAYLOAD, "EVID-000001"],
    )
    resolved = {PAYLOAD: {"status": "in_case", "row": row}}
    f_html = cw.finding_card_html(finding, resolved)
    _assert_inert(f_html)
    assert "HUMAN VALIDATED" not in f_html.replace("&gt;HUMAN VALIDATED&lt;", "")

    doc = SimpleNamespace(id=PAYLOAD, title=PAYLOAD, platform=PAYLOAD, author=PAYLOAD, publication_timestamp=PAYLOAD,
                          collection_timestamp=PAYLOAD, content_hash=PAYLOAD, language=PAYLOAD, raw_metadata=None,
                          source=None, text=PAYLOAD)
    with patch("app.ui.evidence.is_synthetic_document", return_value=False):
        _assert_inert(_doc_header_html(doc, None, body=PAYLOAD))


def test_render_functions_escape_payloads():
    from app.ui import collection_widgets as colw
    from app.ui import workspace_widgets as ww
    from app.ui.case_widgets import render_data_scope_disclosure

    _assert_inert(_captured_markdown(
        colw.render_run_reconciliation,
        {"run_id": PAYLOAD, "status": PAYLOAD, "notes": [], "discovered": 0, "identity_holds": False, "discrepancy": 0},
        {"initiated_by": PAYLOAD},
        key="xss", show_chart=False,
    ))
    with patch("streamlit.button", return_value=False):
        _assert_inert(_captured_markdown(ww.render_propagation_inspector,
                                         {"source_name": PAYLOAD, "target_name": PAYLOAD, "value": PAYLOAD, "lag_hours": PAYLOAD}))
        _assert_inert(_captured_markdown(ww.render_geo_locus_inspector,
                                         {"name": PAYLOAD, "lat": PAYLOAD, "lon": 1, "location_type": PAYLOAD, "country": PAYLOAD,
                                          "region": PAYLOAD, "observations": PAYLOAD, "evidence_ids": [PAYLOAD]}))
    _assert_inert(_captured_markdown(render_data_scope_disclosure, {
        "document_count": PAYLOAD, "publication_range": {"earliest": PAYLOAD, "latest": PAYLOAD},
        "collection_range": {"earliest": PAYLOAD}, "platform_counts": {PAYLOAD: PAYLOAD},
        "documents_missing_publication_timestamp": PAYLOAD,
    }))

    msg = ww.ai_failure_message(PAYLOAD, "global", PAYLOAD, None)
    msg.update(success=True, synthesis=PAYLOAD + " EVID-000001", provider=PAYLOAD, model=PAYLOAD, scope_label=PAYLOAD,
               audit={"valid_citations": [], "invalid_citations": [PAYLOAD], "unauthorized_citations": [PAYLOAD],
                      "uncited_observed_statements": [PAYLOAD], "unregistered_references": []},
               unregistered_context=[{"reference_id": PAYLOAD, "platform": PAYLOAD, "author": PAYLOAD,
                                      "published_at": PAYLOAD, "excerpt": PAYLOAD, "is_synthetic": True}])
    _assert_inert(_captured_markdown(ww.render_ai_message, None, msg, key_prefix="xss", show_provenance=False))


# ---------------------------------------------------------------------------
# End-to-end (AppTest): hostile session data never renders as live HTML
# ---------------------------------------------------------------------------

def _app_run(slug: str, state: Dict, inv: Optional[int] = None):
    from streamlit.testing.v1 import AppTest

    from tests.test_ui_page_smoke import MAIN, _login_token

    at = AppTest.from_file(MAIN, default_timeout=90)
    at.query_params["nav"] = slug
    if inv:
        at.query_params["inv"] = str(inv)
    at.session_state["auth_token"] = _login_token("xss_sweep_admin", "ADMIN")
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    assert len(at.exception) == 0, [str(e.value)[:300] for e in at.exception]
    return at


def _html_bodies(at) -> List[str]:
    return [m.value for m in list(at.markdown) + list(at.sidebar.markdown) if getattr(m, "allow_html", False)]


def test_ai_analyst_page_and_sidebar_escape_hostile_session_data():
    from app.ui.workspace_widgets import ai_failure_message

    msg = ai_failure_message(PAYLOAD, "global", PAYLOAD, None)
    msg.update(success=True, synthesis=PAYLOAD, provider=PAYLOAD, model=PAYLOAD, route=PAYLOAD, runtime=PAYLOAD,
               scope_label=PAYLOAD, audit={"valid_citations": [], "invalid_citations": [PAYLOAD],
                                           "uncited_observed_statements": [PAYLOAD], "unregistered_references": []},
               unregistered_context=[{"reference_id": PAYLOAD, "platform": PAYLOAD, "author": PAYLOAD,
                                      "published_at": PAYLOAD, "excerpt": PAYLOAD, "is_synthetic": False}])
    tel = {"service": PAYLOAD, "model": PAYLOAD, "route": PAYLOAD, "runtime": PAYLOAD}
    at = _app_run("ai_analyst", {
        "chat_history": [{"role": "user", "content": "q", "scope_key": "global"}, msg],
        "last_ai_telemetry": tel,
    })
    bodies = _html_bodies(at)
    joined = "\n".join(bodies)
    assert "&lt;img src=x onerror=alert(1)&gt;" in joined  # payload reached the HTML sinks, escaped
    for b in bodies:
        _assert_inert(b)


@pytest.mark.parametrize("state", [
    {"selected_network_node": PAYLOAD, "inspector_active_mode": "NETWORK_NODE"},
    {"selected_geo_feature": {"name": PAYLOAD, "lat": 1.0, "lon": 2.0, "location_type": PAYLOAD, "country": PAYLOAD,
                              "region": PAYLOAD, "observations": PAYLOAD, "evidence_ids": [PAYLOAD]},
     "inspector_active_mode": "GEO_FEATURE"},
    {"selected_propagation_event": {"source_name": PAYLOAD, "target_name": PAYLOAD, "value": PAYLOAD, "lag_hours": PAYLOAD},
     "inspector_active_mode": "PROPAGATION_EVENT"},
], ids=["node", "geo", "propagation"])
def test_workspace_inspector_escapes_hostile_selection(state):
    at = _app_run("workspace", dict(state, active_investigation_id=1), inv=1)
    bodies = _html_bodies(at)
    assert any("&lt;img src=x onerror=alert(1)&gt;" in b for b in bodies)
    for b in bodies:
        _assert_inert(b)
