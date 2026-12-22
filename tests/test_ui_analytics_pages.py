"""
UI-4 analytics pages (Narratives, Networks, Propagation, Geospatial) + shared chart kit.

* Chart builders return themed figures (no Viridis; token colours in dark AND light mode).
* Cached helpers accept only primitive inputs and compute graph metrics once.
* Pages are scoped to the authorized active investigation (other-case documents excluded).
* Hostile narrative names / authors / text are HTML-escaped wherever unsafe HTML is rendered.
"""

from __future__ import annotations

import json
import re
import textwrap
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from app.ui import chart_kit as K
from app.ui import tokens as T
from app.ui.theme import get_theme_tokens, map_geo_style, network_style

ROOT = Path(__file__).resolve().parent.parent
PAGE_FILES = ["narratives.py", "networks.py", "timeline.py", "geospatial.py", "chart_kit.py"]
MODES = ["dark", "light"]
XSS = '<img src=x onerror=alert(1)>'
XSS_NAME = "<script>alert('narr')</script>"


# ---------------------------------------------------------------------------
# Fixtures: plain data for figure builders
# ---------------------------------------------------------------------------

def _network_data(n_comm: int = 10):
    nodes, edges = {}, []
    for c in range(n_comm):
        members = [f"acct_{c}_{i}" for i in range(3 if c else 5)]
        for i, m in enumerate(members):
            nodes[m] = {"type": "ACCOUNT", "doc_count": i + 1, "degree": 2, "degree_c": 0.1 * (i + 1),
                        "betweenness": 0.01 * i, "pagerank": 0.02, "eigenvector": 0.0, "closeness": 0.1,
                        "community": c}
        for a, b in zip(members, members[1:]):
            edges.append([a, b, 1.0 if c else 4.0, ["mentions"], [1]])
    pos = {n: [float(i), float(i % 7)] for i, n in enumerate(nodes)}
    return nodes, edges, pos


def _fig_json(fig) -> str:
    return fig.to_json().lower()


def _assert_themed(fig, mode):
    tk = get_theme_tokens(mode)
    assert "viridis" not in _fig_json(fig)
    assert fig.layout.font.color == tk["chart_text"]
    assert fig.layout.paper_bgcolor == "rgba(0,0,0,0)"
    for tr in fig.data:
        marker = getattr(tr, "marker", None)
        if marker is not None and getattr(marker, "colorscale", None):
            pytest.fail(f"unexpected colorscale on {tr.type}: {marker.colorscale}")


# ---------------------------------------------------------------------------
# Chart builders
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("mode", MODES)
def test_network_figure_uses_network_style_and_categorical_communities(mode):
    nodes, edges, pos = _network_data()
    fig = K.build_network_figure(nodes, edges, pos, size_metric="degree_c", focus_node="acct_0_1", theme_mode=mode)
    _assert_themed(fig, mode)
    ns = network_style(mode)
    palette = set(ns["categorical"])
    node_traces = [t for t in fig.data if t.mode == "markers+text"]
    assert node_traces, "community node traces missing"
    for t in node_traces:
        assert t.marker.color in palette
        assert t.marker.line.color == ns["node_outline"]
        assert t.textfont.color == ns["node_label"]
    # 10 communities > 7 distinct colours -> the remainder is grouped as "Other communities".
    assert any(t.name.startswith("Other communities") for t in node_traces)
    edge_traces = [t for t in fig.data if t.mode == "lines"]
    assert edge_traces[0].line.color == ns["edge_color"]
    assert edge_traces[0].opacity == ns["edge_opacity"]
    ring = [t for t in fig.data if t.name == "Selected entity"]
    assert ring and ring[0].marker.color == ns["focus_ring"]
    halo = [t for t in fig.data if t.name == "focus halo"]
    assert halo and halo[0].marker.color == ns["focus_halo"]
    assert fig.layout.showlegend is True


def test_network_figure_labels_only_top_k_and_escapes_hover():
    nodes, edges, pos = _network_data(2)
    nodes[XSS] = dict(nodes["acct_0_0"], degree_c=5.0)
    pos[XSS] = [9.0, 9.0]
    fig = K.build_network_figure(nodes, edges, pos, size_metric="degree_c", theme_mode="dark", label_top_k=3)
    labels = [s for t in fig.data if t.mode == "markers+text" for s in t.text if s]
    assert len(labels) == 3
    blob = json.dumps([list(t.hovertext or []) + list(t.text or []) for t in fig.data if t.mode == "markers+text"])
    assert "<img" not in blob and "&lt;img" in blob


@pytest.mark.parametrize("mode", MODES)
def test_time_and_category_builders_are_themed(mode):
    tl = [{"date": f"2026-09-{d:02d}", "count": d % 5} for d in range(1, 20)]
    figs = [
        K.build_lifecycle_figure(tl, "2026-09-04", 4, mode),
        K.build_category_bar({"x": 5, "rss": 3, XSS: 1}, mode),
        K.build_stacked_outcome_bar([("A", 3, "accent_cyan"), ("B", 1, "success_emerald"), ("C", 2, "text_dim")], mode),
        K.build_trajectory_figure({"x": tl, "rss": tl[:5]}, cumulative=True, theme_mode=mode),
    ]
    for f in figs:
        _assert_themed(f, mode)
        assert f.layout.xaxis.tickfont.family == T.FONT_MONO
    tk = get_theme_tokens(mode)
    assert figs[0].data[0].line.color == tk["accent_cyan"]
    assert figs[0].layout.xaxis.title.text.startswith("Publication date")
    assert figs[0].layout.yaxis.title.text == "Documents per day"
    assert {c for c in figs[1].data[0].marker.color} <= set(T.categorical(mode))
    assert "<img" not in json.dumps(list(figs[1].data[0].y))
    assert [b.marker.color for b in figs[2].data] == [tk["accent_cyan"], tk["success_emerald"], tk["text_dim"]]
    assert figs[3].layout.yaxis.title.text == "Cumulative documents"


@pytest.mark.parametrize("mode", MODES)
def test_propagation_sequence_distinguishes_observed_from_inferred(mode):
    t0 = datetime(2026, 4, 1, tzinfo=timezone.utc)
    obs = [
        {"platform": "rss", "first_seen": t0.isoformat(), "last_seen": (t0 + timedelta(days=2)).isoformat(), "count": 4,
         "first_doc_id": 1, "first_author": "a", "lag_hours": 0.0},
        {"platform": "x", "first_seen": (t0 + timedelta(hours=5)).isoformat(),
         "last_seen": (t0 + timedelta(days=1)).isoformat(), "count": 2, "first_doc_id": 2, "first_author": "b", "lag_hours": 5.0},
    ]
    links = [{"source": 0, "target": 1, "source_name": "rss", "target_name": "x", "value": 2, "lag_hours": 5.0}]
    fig = K.build_propagation_sequence_figure(obs, links, theme_mode=mode)
    _assert_themed(fig, mode)
    inferred = [t for t in fig.data if (t.name or "").startswith("Inferred")]
    observed = [t for t in fig.data if (t.name or "").startswith("Observed first")]
    assert inferred and all(t.line.dash == "dash" for t in inferred)
    assert observed and observed[0].marker.symbol == "diamond"
    assert any("+5.0 h" in (a.text or "") for a in fig.layout.annotations)
    assert fig.layout.xaxis.title.text == "Publication time (UTC)"

    sankey = K.build_sankey_figure([{"name": "rss"}, {"name": "x"}], links, theme_mode=mode)
    assert "viridis" not in _fig_json(sankey)
    assert "INFERRED" in sankey.data[0].link.customdata[0]


@pytest.mark.parametrize("mode", MODES)
def test_geo_figure_marks_method_and_uses_map_style(mode):
    loci = [
        {"name": "Coordinate (9.0800, -79.6800)", "lat": 9.08, "lon": -79.68, "location_type": "Explicit Coordinate",
         "method": "explicit_coordinate", "observations": 2, "evidence_ids": {"EVID-1"}},
        {"name": "Panama Canal (Panama)", "lat": 9.08, "lon": -79.68, "location_type": "Canal",
         "method": "gazetteer", "observations": 5, "evidence_ids": set()},
    ]
    fig = K.build_geo_figure(loci, theme_mode=mode)
    _assert_themed(fig, mode)
    geo = map_geo_style(mode)
    assert fig.layout.geo.landcolor == geo["landcolor"]
    assert fig.layout.geo.oceancolor == geo["oceancolor"]
    names = [t.name for t in fig.data]
    assert any(n.startswith("Explicit coordinates") for n in names)
    gaz = [t for t in fig.data if t.name.startswith("Gazetteer")][0]
    assert gaz.marker.symbol.endswith("open")
    assert "not the event location" in gaz.name


# ---------------------------------------------------------------------------
# Cached helpers: primitive inputs only, computed once
# ---------------------------------------------------------------------------

def test_cached_helpers_reject_orm_and_datetime_inputs():
    from app.database.models import Document

    doc = Document(id=1, text="hi @bob", author="alice", platform="x", content_hash="h")
    with pytest.raises(TypeError):
        K.compute_network_bundle([doc])
    with pytest.raises(TypeError):
        K.compute_propagation([{"id": 1, "platform": "x", "published_at": datetime.now(timezone.utc)}])
    with pytest.raises(TypeError):
        K.compute_geo_features([{"document_id": 1, "text": "x", "meta": object()}])
    with pytest.raises(TypeError):
        K.compute_coordination_indicators([{"id": 1, "author": "a", "text": "t", "published_at": {1.5}}])
    assert K.ensure_primitive([{"a": [1, 2.0, None, True, "s"]}]) is not None


def test_network_bundle_computes_metrics_once_and_caches(monkeypatch):
    import app.network.centrality as C
    import app.network.communities as M

    calls = {"cent": 0, "comm": 0}
    real_c, real_m = C.calculate_centralities, M.detect_communities

    def count_c(G):
        calls["cent"] += 1
        return real_c(G)

    def count_m(G):
        calls["comm"] += 1
        return real_m(G)

    monkeypatch.setattr(C, "calculate_centralities", count_c)
    monkeypatch.setattr(M, "detect_communities", count_m)
    K._cached_network_bundle.clear()
    recs = [
        {"id": 9001, "author": "alice", "text": "@bob @carol #tag", "platform": "x", "published_at": None},
        {"id": 9002, "author": "bob", "text": "@alice @dave", "platform": "x", "published_at": None},
        {"id": 9003, "author": "erin", "text": "@frank", "platform": "x", "published_at": None},
    ]
    b1 = K.compute_network_bundle(recs, 1)
    b2 = K.compute_network_bundle(recs, 1)
    assert calls == {"cent": 1, "comm": 1}  # bridging no longer triggers a 2nd/3rd computation
    assert b1 == b2 and b1["node_count"] >= 6
    assert b1["component_count"] == 2 and b1["is_connected"] is False
    assert b1["bridging"] and {"node", "betweenness", "bridging_index"} <= set(b1["bridging"][0])


def test_geo_features_flag_integer_pairs_as_low_precision():
    K._cached_geo.clear()
    feats = K.compute_geo_features([
        {"document_id": 1, "evidence_id": None, "text": "Anchored at 9.0800, -79.6800 near Balboa."},
        {"document_id": 2, "evidence_id": None, "text": "Score was 12, 30 in the final."},
    ])
    explicit = {f["document_id"]: f for f in feats if f["method"] == "explicit_coordinate"}
    assert explicit[1]["decimal_precision"] is True
    assert explicit[2]["decimal_precision"] is False
    assert any(f["method"] == "gazetteer" and f["document_id"] == 1 for f in feats)


def test_timestamp_profile_detects_backfill_and_defaulted_publication():
    t = datetime(2026, 9, 1, tzinfo=timezone.utc)
    backfilled = [{"published_at": (t - timedelta(days=30 + i)).isoformat(), "collected_at": t.isoformat()} for i in range(5)]
    defaulted = [{"published_at": t.isoformat(), "collected_at": (t + timedelta(seconds=5)).isoformat()} for _ in range(5)]
    assert K.timestamp_profile(backfilled)["backfilled"] is True
    p = K.timestamp_profile(defaulted)
    assert p["defaulted_publication_suspected"] is True and p["backfilled"] is False


# ---------------------------------------------------------------------------
# Static guarantees for page files
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("fname", PAGE_FILES)
def test_page_files_have_no_hex_colours_viridis_or_unscoped_queries(fname):
    src = (ROOT / "app" / "ui" / fname).read_text(encoding="utf-8")
    code = re.sub(r'"""[\s\S]*?"""', "", src)
    assert not re.search(r"#[0-9a-fA-F]{6}\b|#[0-9a-fA-F]{3}\b", code), f"{fname}: hard-coded hex colour"
    assert "Viridis" not in code
    assert "session.query(Investigation)" not in code
    assert "Document.author ==" not in code
    assert "st.rerun(" not in code


# ---------------------------------------------------------------------------
# AppTest harness on a private in-memory database (does not touch the shared fixture DB)
# ---------------------------------------------------------------------------

_SCRIPT = textwrap.dedent('''
    import streamlit as st
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.database.models import Base, Document, Evidence, Investigation, Narrative, NarrativeDocument
    from app.auth.models import Role, User

    @st.cache_resource
    def _db():
        eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        Base.metadata.create_all(eng)
        S = sessionmaker(bind=eng)
        s = S()
        a = Investigation(title="Case Alpha", research_question="alpha?", status="OPEN")
        b = Investigation(title="Case Bravo", research_question="bravo?", status="OPEN")
        s.add_all([a, b]); s.flush()
        t0 = datetime(2026, 9, 1, 12, tzinfo=timezone.utc)
        docs = []
        for i, (inv, author, text, plat) in enumerate([
            (a, "alpha_author", "Panama Canal update @alpha_peer #alphatag " + XSS_TEXT, "rss"),
            (a, XSS_AUTHOR, "Reply @alpha_author about Panama Canal 9.0800, -79.6800", "x"),
            (b, "bravo_author", "Bravo text @bravo_peer #bravotag near Rotterdam", "rss"),
        ]):
            d = Document(text=text, author=author, platform=plat, url=f"https://ex.invalid/{i}",
                         publication_timestamp=t0 + timedelta(hours=6 * i),
                         collection_timestamp=t0 + timedelta(hours=6 * i + 1), content_hash=f"h{i}")
            s.add(d); s.flush(); docs.append((inv, d))
            s.add(Evidence(evidence_id=f"EVID-90000{i}", investigation_id=inv.id, document_id=d.id, excerpt=text))
        n = Narrative(name=XSS_NAME, description="desc " + XSS_TEXT)
        s.add(n); s.flush()
        for inv, d in docs:
            s.add(NarrativeDocument(narrative_id=n.id, document_id=d.id, similarity_score=0.9))
        s.commit()
        return S, a.id, b.id

    S, A, B = _db()
    session = S()
    role = st.session_state.get("_role", "ADMIN")
    st.session_state["_ui_current_user"] = User(username="ui4_user", role=Role(role), password_hash="x", is_active=True,
                                                authorized_investigation_ids=st.session_state.get("_auth_ids"))
    st.session_state["active_investigation_id"] = A if st.session_state.get("_case") == "A" else B
    page = st.session_state.get("_page", "narratives")
    if page == "narratives":
        from app.ui.narratives import render_narratives_view as render
    elif page == "networks":
        from app.ui.networks import render_networks_view as render
    elif page == "propagation":
        from app.ui.timeline import render_propagation_view as render
    else:
        from app.ui.geospatial import render_geospatial_view as render
    render(session)
''')


def _app(page: str, case: str = "A", role: str = "ADMIN", auth_ids=None) -> AppTest:
    script = (
        f"XSS_TEXT = {XSS!r}\nXSS_AUTHOR = {XSS!r}\nXSS_NAME = {XSS_NAME!r}\n" + _SCRIPT
    )
    at = AppTest.from_string(script, default_timeout=60)
    at.session_state["_page"] = page
    at.session_state["_case"] = case
    at.session_state["_role"] = role
    at.session_state["_auth_ids"] = auth_ids
    at.run()
    assert len(at.exception) == 0, " | ".join(str(e.value)[:400] for e in at.exception)
    return at


def _chart_spec(ch) -> str:
    proto = ch.proto
    spec = getattr(proto, "spec", "") or getattr(getattr(proto, "figure", None), "spec", "")
    return str(spec)


def _visible_text(at: AppTest) -> str:
    parts = [m.value for m in at.markdown] + [c.value for c in at.caption]
    for sb in at.selectbox:
        parts.extend(str(o) for o in sb.options)
    for df in at.dataframe:
        parts.append(df.value.to_csv() if hasattr(df.value, "to_csv") else str(df.value))
    for ch in at.get("plotly_chart"):
        parts.append(_chart_spec(ch))
    return "\n".join(parts)


@pytest.mark.parametrize("page", ["narratives", "networks", "propagation", "geospatial"])
def test_pages_escape_hostile_strings(page):
    at = _app(page, "A")
    raw_html = "\n".join(m.value for m in at.markdown)
    assert "<img src=x" not in raw_html
    assert "<script>alert" not in raw_html
    charts = "\n".join(_chart_spec(ch) for ch in at.get("plotly_chart"))
    if page != "narratives":
        assert charts, f"{page}: no chart spec captured"
    assert "<img src=x" not in charts and "<script>" not in charts
    assert "viridis" not in charts.lower()


def test_narratives_page_shows_escaped_name_and_author():
    at = _app("narratives", "A")
    raw_html = "\n".join(m.value for m in at.markdown)
    assert "&lt;img src=x onerror=alert(1)&gt;" in raw_html  # author / description rendered, escaped


@pytest.mark.parametrize("page", ["networks", "propagation", "geospatial", "narratives"])
def test_scoped_pages_exclude_other_case_documents(page):
    at = _app(page, "A")
    text = _visible_text(at)
    assert "bravo" not in text.lower(), f"{page}: case Bravo content leaked into case Alpha scope"
    assert "EVID-900002" not in text
    if page in ("networks", "propagation"):
        assert "alpha_author" in text


def test_unauthorized_case_falls_back_to_labelled_global_catalog():
    # Analyst authorized only for Alpha requests Bravo -> not shown as case scope.
    at = _app("networks", "B", role="ANALYST", auth_ids=[1])
    text = _visible_text(at)
    assert "not accessible" in text
    assert "GLOBAL CATALOG" in text
    assert "Case Bravo" not in text
    assert "EVID-900002" not in text  # evidence of an inaccessible case is never shown
