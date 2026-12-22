"""
Deterministic synthetic ground-truth generator for Analytical Validation Beta v2.

INDEPENDENCE CONTRACT
---------------------
This module does not import any detector (app.nlp.*, app.network.*, app.investigations.*,
app.evidence.*) and does not read any detector parameter. Labels are a by-product of the
generative process (who was *made* to coordinate, which story a copy was *derived* from,
which investigation a record was *collected for*), never a by-product of detector output.
Parameter ranges come exclusively from app.evaluation.validation_spec.SPLITS and deliberately
straddle detector defaults (e.g. coordination jitter > 300 s, near-duplicate Jaccard < 0.8).

GENERATIVE PROCESSES (summary; full description in docs/ANALYTICAL_VALIDATION_REPORT.md)
--------------------------------------------------------------------------------------
Text: posts are random token sequences drawn from a world-specific topic vocabulary mixed with
generic filler. Two independently generated posts therefore share topic words but have low
token overlap, as unrelated organic posts on one topic typically do.

Coordination world: background accounts post 1..k organic posts at uniform times over the
world span. Positive (coordinated) groups re-post a shared campaign template per burst, each
member at burst_time + U(0, J) seconds with per-token edits at rate e:
  tight_exact  (J tight, e = 0)        light_edit (J tight, e light)
  heavy_edit   (J tight, e heavy)      loose_jitter (J loose > 300 s, e light)
Negative controls (NOT coordinated by construction):
  wire_syndication: distinct legitimate outlets publish the identical wire text at
                    release + U(stagger) minutes;
  organic_burst:    many accounts post independently generated text about one breaking event
                    inside a short window, often sharing a trending hashtag / news URL;
  organic_quote:    accounts quote the same official statement verbatim plus their own
                    independently generated commentary.

Other suites (syndication, scoping, citations, temporal, lifecycle, themes, network,
propagation, robustness) are described next to their generator functions.
"""

from __future__ import annotations

import random
import string
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

BASE_TIME = datetime(2026, 9, 1, 0, 0, 0, tzinfo=timezone.utc)

# ---------------------------------------------------------------------------
# Vocabularies (hand-written word lists; no relation to detector internals)
# ---------------------------------------------------------------------------
FILLER = (
    "officials report update today week new according statement local regional people "
    "group early later morning evening latest source sources public reports noted amid "
    "while after before during across city country region concerns plans response "
    "comment details claims several many first second third major minor"
).split()

TOPIC_VOCABS: Dict[str, List[str]] = {
    "energy": "grid substation outage voltage turbine pipeline refinery power utility transformer blackout fuel reactor".split(),
    "shipping": "vessel cargo container harbor freight tanker berth customs manifest crane terminal convoy shipment".split(),
    "elections": "ballot polling turnout candidate precinct registration recount campaign voter district tally constituency".split(),
    "health": "clinic vaccine hospital outbreak dosage patients symptoms ward pharmacy screening infection treatment".split(),
    "finance": "bond yield liquidity deposit lender currency inflation treasury auditor bankruptcy margin exchange".split(),
    "cyber": "malware ransomware exploit firewall breach phishing botnet patch credential intrusion server outage".split(),
}

PLATFORMS = ["x", "telegram", "bluesky", "forum", "news", "video", "blog", "mastodon"]

OUTLET_NAMES = [
    "northgazette", "harborwire", "metroledger", "valleytimes", "coastalpost", "summitnews",
    "riverdispatch", "plainsherald", "capitalbulletin", "bayobserver", "lakesidejournal", "eastreview",
]

# Confusable narrative families: narratives inside a family share surface keywords but are
# semantically unrelated (keyword collisions).
THEME_FAMILIES: Dict[str, Dict[str, Any]] = {
    "chip": {
        "shared": ["chip", "chips", "export", "controls"],
        "narratives": {
            "chip/semiconductor": "semiconductor lithography wafer foundry transistor fabrication nanometer licensing microelectronics equipment".split(),
            "chip/potato_snack": "potato snack crisps seasoning flavor packaging grocery salted frying bakery".split(),
            "chip/casino": "casino poker gaming roulette dealer wager jackpot tables gambling croupier".split(),
        },
    },
    "port": {
        "shared": ["port", "ports"],
        "narratives": {
            "port/maritime": "harbor vessel cargo berth dock freight tanker quay shipping container".split(),
            "port/software": "codebase compiler library linux binary refactor developers repository kernel build".split(),
            "port/wine": "vineyard vintage cellar fortified douro grapes barrel tasting sommelier bottle".split(),
        },
    },
    "virus": {
        "shared": ["virus", "outbreak", "spread"],
        "narratives": {
            "virus/computer": "malware ransomware encryption servers patch exploit antivirus network firmware hackers".split(),
            "virus/influenza": "influenza hospital patients vaccine symptoms fever clinic epidemiologists ward respiratory".split(),
        },
    },
    "bank": {
        "shared": ["bank", "banks"],
        "narratives": {
            "bank/river": "river flooding erosion levee riverbank sediment water flood embankment rainfall".split(),
            "bank/central": "interest rates inflation monetary policy lending treasury bonds governor liquidity".split(),
        },
    },
    "strike": {
        "shared": ["strike", "strikes"],
        "narratives": {
            "strike/labor": "union workers wages picket negotiations walkout employers contract overtime factory".split(),
            "strike/military": "missile airbase drone munitions targets airstrike artillery battalion warplanes ceasefire".split(),
            "strike/lightning": "lightning thunderstorm bolt weather storm thunder meteorologists electrical forecast rainfall".split(),
        },
    },
    "crane": {
        "shared": ["crane", "cranes"],
        "narratives": {
            "crane/construction": "tower construction scaffold steel contractor building site hoist concrete skyscraper".split(),
            "crane/bird": "birds migration wetland flock wildlife nesting species ornithologists marsh feathers".split(),
        },
    },
}

SCOPING_RELEVANT = "semiconductor lithography wafer foundry licensing export controls microelectronics equipment restrictions dual-use".split()
SCOPING_COLLISION = "potato chip snack casino poker chip seasoning gaming export controls tariff".split()
SCOPING_OTHER_CASE = "baltic undersea cable pipeline seabed anchor coastguard inspection subsea damage".split()


def _rng(seed: int) -> random.Random:
    return random.Random(seed)


def _sentence(rng: random.Random, vocab: List[str], n_words: int, topic_frac: float = 0.6) -> str:
    words = [rng.choice(vocab) if rng.random() < topic_frac else rng.choice(FILLER) for _ in range(n_words)]
    return " ".join(words)


def _edit(rng: random.Random, tokens: List[str], rate: float, vocab: List[str]) -> List[str]:
    """Per-token substitution with prob=rate; insertion/deletion each with prob=rate/2."""
    out: List[str] = []
    for t in tokens:
        r = rng.random()
        if r < rate / 2 and len(tokens) > 4:
            continue  # deletion
        out.append(rng.choice(vocab + FILLER) if rng.random() < rate else t)
        if rng.random() < rate / 2:
            out.append(rng.choice(vocab + FILLER))  # insertion
    return out


def _jaccard(a: str, b: str) -> float:
    sa, sb = set(a.lower().split()), set(b.lower().split())
    return len(sa & sb) / len(sa | sb) if (sa and sb) else 0.0


def _u(rng: random.Random, rng_range: Tuple[float, float]) -> float:
    return rng.uniform(float(rng_range[0]), float(rng_range[1]))


def _ri(rng: random.Random, rng_range: Tuple[int, int]) -> int:
    return rng.randint(int(rng_range[0]), int(rng_range[1]))


# ---------------------------------------------------------------------------
# 1. Coordination worlds
# ---------------------------------------------------------------------------
POSITIVE_KINDS = ["tight_exact", "light_edit", "heavy_edit", "loose_jitter"]
NEGATIVE_KINDS = ["wire_syndication", "organic_burst", "organic_quote"]


def generate_coordination_worlds(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    worlds = []
    for w in range(int(cfg["n_worlds"])):
        worlds.append(_coordination_world(rng, cfg, w))
    return worlds


def _coordination_world(rng: random.Random, cfg: Dict[str, Any], w: int) -> Dict[str, Any]:
    start = BASE_TIME + timedelta(days=3 * w)
    span_s = _u(rng, cfg["world_span_hours"]) * 3600.0
    topic = rng.choice(sorted(TOPIC_VOCABS))
    vocab = TOPIC_VOCABS[topic]
    platforms = rng.sample(PLATFORMS, k=rng.randint(2, 5))
    docs: List[Dict[str, Any]] = []
    accounts: Dict[str, Dict[str, Any]] = {}
    groups: List[Dict[str, Any]] = []
    handle_ids = list(range(10000))
    rng.shuffle(handle_ids)
    hid = iter(handle_ids)

    def new_handle() -> str:
        return f"acct{w:02d}_{next(hid):04d}"

    def add_doc(author: str, text: str, t_s: float, platform: Optional[str] = None) -> None:
        docs.append({
            "id": len(docs) + 1,
            "author": author,
            "text": text,
            "platform": platform or rng.choice(platforms),
            "published_at": start + timedelta(seconds=t_s),
        })

    topic_tags = ["#" + rng.choice(vocab) + rng.choice(["news", "watch", "update"]) for _ in range(3)]

    # Background organic accounts
    for _ in range(_ri(rng, cfg["background_accounts"])):
        h = new_handle()
        accounts[h] = {"coordinated": False, "role": "background", "group_id": None}
        for _p in range(_ri(rng, cfg["background_posts_per_account"])):
            text = _sentence(rng, vocab, rng.randint(10, 22))
            if rng.random() < 0.3:
                text += " " + rng.choice(topic_tags)
            if rng.random() < 0.2:
                text += f" https://{rng.choice(OUTLET_NAMES)}.example/a/{rng.randint(1000, 9999)}"
            add_doc(h, text, rng.uniform(0, span_s))

    # Positive coordinated groups
    has_positive = rng.random() < float(cfg["p_world_has_positive"])
    if has_positive:
        for _g in range(rng.randint(1, 3)):
            kind = rng.choice(POSITIVE_KINDS)
            gid = f"W{w:02d}-G{len(groups) + 1}-{kind}"
            members = [new_handle() for _ in range(_ri(rng, cfg["group_size"]))]
            for m in members:
                accounts[m] = {"coordinated": True, "role": kind, "group_id": gid}
            if kind == "tight_exact":
                rate, jitter = 0.0, _u(rng, cfg["tight_jitter_s"])
            elif kind == "light_edit":
                rate, jitter = _u(rng, cfg["light_edit_rate"]), _u(rng, cfg["tight_jitter_s"])
            elif kind == "heavy_edit":
                rate, jitter = _u(rng, cfg["heavy_edit_rate"]), _u(rng, cfg["tight_jitter_s"])
            else:
                rate, jitter = _u(rng, cfg["light_edit_rate"]), _u(rng, cfg["loose_jitter_s"])
            realized_j: List[float] = []
            n_bursts = _ri(rng, cfg["posts_per_member"])
            campaign_tag = "#" + rng.choice(vocab) + rng.choice(["now", "truth", "alert"])
            campaign_url = f"https://campaign{w}{len(groups)}.example/p" if rng.random() < float(cfg["p_share_campaign_url"]) else None
            for _b in range(n_bursts):
                template = _sentence(rng, vocab, rng.randint(14, 24)).split()
                burst_t = rng.uniform(0, max(1.0, span_s - jitter))
                platform = rng.choice(platforms)
                for m in members:
                    toks = _edit(rng, template, rate, vocab) if rate > 0 else list(template)
                    text = " ".join(toks) + " " + campaign_tag + (f" {campaign_url}" if campaign_url else "")
                    realized_j.append(_jaccard(" ".join(template), " ".join(toks)))
                    add_doc(m, text, burst_t + rng.uniform(0, jitter), platform if rng.random() < 0.7 else None)
            groups.append({
                "group_id": gid, "kind": kind, "coordinated": True, "members": members,
                "params": {"edit_rate": round(rate, 4), "max_jitter_s": round(jitter, 1), "bursts": n_bursts,
                           "mean_jaccard_to_template": round(sum(realized_j) / len(realized_j), 3) if realized_j else None},
            })

    # Negative controls
    if rng.random() < 0.8:  # wire syndication
        gid = f"W{w:02d}-N{len(groups) + 1}-wire_syndication"
        outlets = rng.sample(OUTLET_NAMES, k=min(len(OUTLET_NAMES), _ri(rng, cfg["wire_outlets"])))
        outlets = [f"{o}_w{w:02d}" for o in outlets]
        for o in outlets:
            accounts[o] = {"coordinated": False, "role": "wire_syndication", "group_id": gid}
        n_stories = rng.randint(1, 2)
        for _s in range(n_stories):
            wire_text = "WIRE: " + _sentence(rng, vocab, rng.randint(25, 40), topic_frac=0.5) + "."
            release = rng.uniform(0, span_s * 0.7)
            for o in outlets:
                add_doc(o, wire_text, release + _u(rng, cfg["wire_stagger_min"]) * 60.0, "news")
        groups.append({"group_id": gid, "kind": "wire_syndication", "coordinated": False, "members": outlets,
                       "params": {"stories": n_stories}})

    if rng.random() < 0.7:  # organic burst around a breaking event
        gid = f"W{w:02d}-N{len(groups) + 1}-organic_burst"
        members = [new_handle() for _ in range(_ri(rng, cfg["burst_accounts"]))]
        window = _u(rng, cfg["burst_window_s"])
        t0 = rng.uniform(0, max(1.0, span_s - window))
        trend = "#" + rng.choice(vocab) + "breaking"
        news_url = f"https://{rng.choice(OUTLET_NAMES)}.example/breaking/{rng.randint(100, 999)}"
        for m in members:
            accounts[m] = {"coordinated": False, "role": "organic_burst", "group_id": gid}
            text = _sentence(rng, vocab, rng.randint(8, 18))
            if rng.random() < 0.8:
                text += " " + trend
            if rng.random() < 0.5:
                text += " " + news_url
            add_doc(m, text, t0 + rng.uniform(0, window))
        groups.append({"group_id": gid, "kind": "organic_burst", "coordinated": False, "members": members,
                       "params": {"window_s": round(window, 1)}})

    if rng.random() < 0.6:  # organic quoting of an official statement
        gid = f"W{w:02d}-N{len(groups) + 1}-organic_quote"
        members = [new_handle() for _ in range(_ri(rng, cfg["quote_accounts"]))]
        quote = _sentence(rng, vocab, rng.randint(12, 18), topic_frac=0.5)
        t0 = rng.uniform(0, span_s * 0.8)
        for m in members:
            accounts[m] = {"coordinated": False, "role": "organic_quote", "group_id": gid}
            commentary = _sentence(rng, vocab, _ri(rng, cfg["quote_commentary_words"]), topic_frac=0.4)
            text = f'{commentary} "{quote}"' if rng.random() < 0.5 else f'"{quote}" {commentary}'
            add_doc(m, text, t0 + rng.uniform(0, rng.uniform(1800, 10800)))
        groups.append({"group_id": gid, "kind": "organic_quote", "coordinated": False, "members": members,
                       "params": {}})

    rng.shuffle(docs)
    return {
        "world_id": f"W{w:02d}", "topic": topic, "docs": docs, "accounts": accounts,
        "groups": groups, "has_positive": has_positive,
    }


# ---------------------------------------------------------------------------
# 2. Duplicate / syndication worlds
# ---------------------------------------------------------------------------
# Each story has an original appearance plus wire copies by distinct sources. A copy is a
# byte-identical "exact" copy, a normalisation-invariant "format" variant (case/whitespace/
# punctuation/HTML only), or a "near" duplicate (token edits). Optional same-source "replay".
# Additional single-appearance stories on the same topic act as independent reporting.

def _format_variant(rng: random.Random, text: str) -> str:
    ops = rng.sample(["upper", "spaces", "punct", "html", "title"], k=rng.randint(1, 3))
    out = text
    if "title" in ops:
        out = " ".join(w.capitalize() for w in out.split(" "))
    if "upper" in ops:
        out = out.upper()
    if "spaces" in ops:
        out = out.replace(" ", "  ").replace("  ", " \n ", 1)
    if "punct" in ops:
        out = out + " !!"
        out = out.replace(" ", ", ", 1)
    if "html" in ops:
        out = f"<p>{out}</p>"
    return out


def generate_syndication_worlds(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    worlds = []
    for w in range(int(cfg["n_worlds"])):
        topic = rng.choice(sorted(TOPIC_VOCABS))
        vocab = TOPIC_VOCABS[topic]
        start = BASE_TIME + timedelta(days=2 * w)
        sources = [f"src{w:02d}_{i:04d}" for i in range(5000)]
        rng.shuffle(sources)
        src_iter = iter(sources)
        appearances: List[Dict[str, Any]] = []
        stories: List[Dict[str, Any]] = []

        def add(story_id: str, text: str, source: str, variant: str, t_h: float) -> None:
            appearances.append({
                "appearance_key": len(appearances) + 1, "story_id": story_id, "text": text,
                "source_name": source, "variant": variant, "platform": rng.choice(["news", "rss", "web"]),
                "published_at": start + timedelta(hours=t_h),
            })

        for s in range(_ri(rng, cfg["stories"])):
            sid = f"W{w:02d}-S{s:03d}"
            base = _sentence(rng, vocab, rng.randint(20, 35), topic_frac=0.55)
            t0 = rng.uniform(0, 48)
            orig_src = next(src_iter)
            add(sid, base, orig_src, "original", t0)
            variants = ["original"]
            for _c in range(_ri(rng, cfg["wire_copies"])):
                r = rng.random()
                if r < float(cfg["near_dup_prob"]):
                    rate = _u(rng, cfg["near_dup_edit_rate"])
                    txt = " ".join(_edit(rng, base.split(), rate, vocab))
                    v = "near" if txt != base else "exact"
                elif r < float(cfg["near_dup_prob"]) + float(cfg["format_variant_prob"]) * (1 - float(cfg["near_dup_prob"])):
                    txt, v = _format_variant(rng, base), "format"
                else:
                    txt, v = base, "exact"
                add(sid, txt, next(src_iter), v, t0 + rng.uniform(0.05, 12))
                variants.append(v)
            if rng.random() < float(cfg["replay_prob"]):
                add(sid, base, orig_src, "replay", t0 + rng.uniform(1, 24))
                variants.append("replay")
            stories.append({"story_id": sid, "variants": variants})

        for k in range(_ri(rng, cfg["independent_same_topic"])):
            sid = f"W{w:02d}-I{k:03d}"
            add(sid, _sentence(rng, vocab, rng.randint(20, 35), topic_frac=0.55), next(src_iter), "original", rng.uniform(0, 48))
            stories.append({"story_id": sid, "variants": ["original"]})

        rng.shuffle(appearances)
        worlds.append({"world_id": f"W{w:02d}", "topic": topic, "appearances": appearances, "stories": stories})
    return worlds


def expected_syndication_category(apps: List[Dict[str, Any]]) -> str:
    """Ground-truth category for one story, derived from how its copies were generated."""
    sources = {a["source_name"] for a in apps}
    if len(apps) == 1:
        return "INDEPENDENT_REPORTING"
    if len(sources) == 1:
        return "EXACT_SAME_SOURCE_DUPLICATE"
    if any(a["variant"] == "near" for a in apps):
        return "NEAR_DUPLICATE_SYNDICATION"
    return "EXACT_CROSS_SOURCE_SYNDICATION"


# ---------------------------------------------------------------------------
# 3. Scoping worlds (records to ingest into a temp DB)
# ---------------------------------------------------------------------------
# Each world defines operational investigation A, an operational investigation B whose id
# is a textual superstring of A's id (LIKE-prefilter trap, e.g. 3 vs 31), and a synthetic
# investigation S. Record kinds and their ground truth are listed in SCOPING_KINDS.

SCOPING_KINDS = {
    # kind: (in operational scope of A, topically relevant to A, in scope of B)
    "a_relevant": (True, True, False),
    "a_collision": (True, False, False),
    "b_only": (False, False, True),
    "shared_cross_source": (True, True, True),
    "shared_same_source_merge": (True, True, True),
    "a_evidence_only": (True, True, False),
    "a_synthetic": (False, True, False),
    "malformed_metadata": (False, True, False),
    "unscoped": (False, True, False),
}


def generate_scoping_worlds(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    worlds = []
    for w in range(int(cfg["n_worlds"])):
        a_id = rng.choice([3, 4, 5, 7, 8, 9])
        b_id = a_id * 10 + rng.randint(0, 9)
        s_id = 1 if a_id != 1 else 2
        recs: List[Dict[str, Any]] = []
        t0 = BASE_TIME + timedelta(days=w)

        def rec(kind: str, text: str, **kw: Any) -> None:
            recs.append({"key": f"W{w:02d}-R{len(recs):04d}", "kind": kind, "text": text,
                         "published_at": t0 + timedelta(minutes=rng.randint(0, 5000)), **kw})

        n = _ri(rng, cfg["docs_per_investigation"])
        for _ in range(n):
            rec("a_relevant", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
        for _ in range(_ri(rng, cfg["collision_docs"])):
            rec("a_collision", _sentence(rng, SCOPING_COLLISION, rng.randint(12, 20)))
        for _ in range(n):
            rec("b_only", _sentence(rng, SCOPING_OTHER_CASE, rng.randint(12, 20)))
        for _ in range(_ri(rng, cfg["shared_docs"])):
            rec("shared_cross_source", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
            rec("shared_same_source_merge", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
        for _ in range(max(2, n // 6)):
            rec("a_evidence_only", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
            rec("unscoped", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
        for _ in range(_ri(rng, cfg["synthetic_docs"])):
            rec("a_synthetic", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)))
        for i in range(3):
            rec("malformed_metadata", _sentence(rng, SCOPING_RELEVANT, rng.randint(12, 20)), malformed_variant=i)
        rng.shuffle(recs)
        worlds.append({"world_id": f"W{w:02d}", "a_id": a_id, "b_id": b_id, "s_id": s_id, "records": recs})
    return worlds


# ---------------------------------------------------------------------------
# 4. Citation worlds
# ---------------------------------------------------------------------------
# Evidence registry: tokens for investigation A, investigation B and unassigned catalog
# evidence (random, non-sequential numbers, some with 7 digits). Each synthesis cites a random
# mix of token types. Expected verdict per type follows the documented validate_citations
# policy (authorized AND exists AND not attached to another investigation).

CITATION_TYPES = {
    # type: should_be_accepted
    "valid_authorized": True,
    "unassigned_authorized": True,
    "unauthorized_same_case": False,
    "cross_case_authorized": False,
    "cross_case_unauthorized": False,
    "fabricated_unauthorized": False,
    "fabricated_authorized": False,
    "unassigned_unauthorized": False,
}

LOOKALIKE_FORMS = ["lower", "short", "space", "fullwidth_dash"]


def _token(rng: random.Random, used: set) -> str:
    while True:
        digits = 7 if rng.random() < 0.1 else 6
        tok = "EVID-" + "".join(rng.choice(string.digits) for _ in range(digits))
        if tok not in used:
            used.add(tok)
            return tok


def generate_citation_worlds(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    worlds = []
    for w in range(int(cfg["n_worlds"])):
        used: set = set()
        a_tokens = [_token(rng, used) for _ in range(_ri(rng, cfg["evidence_per_investigation"]))]
        b_tokens = [_token(rng, used) for _ in range(_ri(rng, cfg["evidence_per_investigation"]))]
        u_tokens = [_token(rng, used) for _ in range(rng.randint(3, 8))]
        authorized_a = rng.sample(a_tokens, k=max(1, len(a_tokens) // 2))
        unauth_a = [t for t in a_tokens if t not in authorized_a]
        authorized_u = rng.sample(u_tokens, k=max(1, len(u_tokens) // 2))
        unauth_u = [t for t in u_tokens if t not in authorized_u]
        cross_auth = rng.sample(b_tokens, k=max(1, len(b_tokens) // 3))  # erroneously supplied to context
        cross_unauth = [t for t in b_tokens if t not in cross_auth]
        fabricated_auth = [_token(rng, used) for _ in range(2)]  # authorized but not in registry
        pools = {
            "valid_authorized": authorized_a, "unassigned_authorized": authorized_u,
            "unauthorized_same_case": unauth_a or authorized_a, "cross_case_authorized": cross_auth,
            "cross_case_unauthorized": cross_unauth or cross_auth, "fabricated_authorized": fabricated_auth,
            "unassigned_unauthorized": unauth_u or authorized_u,
        }
        syntheses = []
        for s in range(_ri(rng, cfg["syntheses"])):
            cites: List[Dict[str, str]] = []
            seen = set()
            for _ in range(rng.randint(1, 6)):
                ctype = rng.choice(sorted(CITATION_TYPES))
                tok = _token(rng, used) if ctype == "fabricated_unauthorized" else rng.choice(pools[ctype])
                if tok in seen:
                    continue
                seen.add(tok)
                cites.append({"token": tok, "type": ctype})
            parts = []
            for c in cites:
                fmt = rng.choice(["[{t}]", "({t})", "{t}.", "see {t},", "[{t}; ref]"])
                parts.append(_sentence(rng, FILLER, rng.randint(5, 10), topic_frac=0.0) + " " + fmt.format(t=c["token"]))
            lookalikes = []
            if rng.random() < 0.3:
                base = "EVID-" + "".join(rng.choice(string.digits) for _ in range(6))
                form = rng.choice(LOOKALIKE_FORMS)
                look = {"lower": base.lower(), "short": base[:-1], "space": base.replace("-", " "),
                        "fullwidth_dash": base.replace("-", "\u2011")}[form]
                lookalikes.append({"text": look, "form": form})
                parts.append("as reported " + look)
            syntheses.append({"synthesis_id": f"W{w:02d}-Y{s:03d}", "text": " ".join(parts),
                              "citations": cites, "lookalikes": lookalikes})
        worlds.append({
            "world_id": f"W{w:02d}", "a_id": 3, "b_id": 2,
            "registry": {"A": a_tokens, "B": b_tokens, "unassigned": u_tokens},
            "authorized_tokens": sorted(authorized_a + authorized_u + cross_auth + fabricated_auth),
            "syntheses": syntheses,
        })
    return worlds


# ---------------------------------------------------------------------------
# 5. Temporal window cases (detect_emerging_themes)
# ---------------------------------------------------------------------------
# Counts per window are fixed by construction; docs are placed uniformly strictly inside
# their window, optionally plus docs exactly ON a cutoff (documented half-open windows
# [cutoff, next_cutoff)). Collection timestamps are deliberately drawn from a different
# distribution (bulk collection near the reference time) to expose publication/ingestion
# confusion. Some docs have missing or malformed publication timestamps.

def generate_temporal_cases(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    cases = []
    for c in range(int(cfg["n_cases"])):
        w = float(rng.randint(int(cfg["window_hours"][0]), int(cfg["window_hours"][1])))
        now = BASE_TIME + timedelta(days=60 + c, hours=rng.randint(0, 23))
        counts = {k: rng.randint(0, int(cfg["max_count"])) for k in ("recent", "prior", "baseline")}
        n_older = rng.randint(1, 3) if rng.random() < 0.5 else 0
        r_cut = now - timedelta(hours=w)
        p_cut = r_cut - timedelta(hours=w)
        b_cut = p_cut - timedelta(hours=w)
        stamps: List[Tuple[datetime, str]] = []

        def inside(lo: datetime, hi: datetime) -> datetime:
            span = (hi - lo).total_seconds()
            return lo + timedelta(seconds=rng.uniform(1.0, span - 1.0))

        for _ in range(counts["recent"]):
            stamps.append((inside(r_cut, now), "recent"))
        for _ in range(counts["prior"]):
            stamps.append((inside(p_cut, r_cut), "prior"))
        for _ in range(counts["baseline"]):
            stamps.append((inside(b_cut, p_cut), "baseline"))
        for _ in range(n_older):
            stamps.append((b_cut - timedelta(hours=rng.uniform(1, 200)), "older"))
        if rng.random() < float(cfg["p_boundary_docs"]):
            stamps.append((r_cut, "recent"))
            stamps.append((p_cut, "prior"))
        docs = []
        fmt_choices = ["aware_utc", "aware_offset", "iso_z", "naive_utc"]
        for i, (ts, win) in enumerate(stamps):
            fmt = rng.choice(fmt_choices)
            if fmt == "aware_offset":
                val: Any = ts.astimezone(timezone(timedelta(hours=rng.choice([-7, 5.5, 9]))))
            elif fmt == "iso_z":
                val = ts.strftime("%Y-%m-%dT%H:%M:%S.%f") + "Z"
            elif fmt == "naive_utc":
                val = ts.replace(tzinfo=None)
            else:
                val = ts
            docs.append({"id": i + 1, "text": "regional grid maintenance outage update", "platform": "news",
                         "author": f"a{i}", "published_at": val, "_window": win,
                         "collected_at": now - timedelta(minutes=rng.uniform(0, 120))})
        n_missing = sum(1 for _ in range(len(docs) + 2) if rng.random() < float(cfg["p_missing_ts"]))
        for j in range(n_missing):
            docs.append({"id": len(docs) + 1, "text": "regional grid maintenance outage update", "platform": "news",
                         "author": f"m{j}", "published_at": rng.choice([None, "not-a-date", ""]), "_window": "missing",
                         "collected_at": now - timedelta(minutes=rng.uniform(0, 120))})
        if not docs:
            docs.append({"id": 1, "text": "regional grid maintenance outage update", "platform": "news",
                         "author": "solo", "published_at": inside(r_cut, now), "_window": "recent",
                         "collected_at": now})
        rng.shuffle(docs)
        cases.append({"case_id": f"T{c:03d}", "window_hours": w, "reference_time": now, "docs": docs})
    return cases


# ---------------------------------------------------------------------------
# 6. Lifecycle cases (calculate_narrative_lifecycle)
# ---------------------------------------------------------------------------
# Daily publication counts follow a generative trajectory class:
#   growing   - rises to its unique maximum on the final day
#   peaking   - unique maximum 1-2 days before the final day
#   declining - unique maximum in the first half, then decays
#   emerging  - fewer than 10 documents in total
# Timestamps are uniform within each UTC day and serialised with assorted UTC offsets.
# Collection timestamps follow a different (bulk backfill) profile.

LIFECYCLE_CLASS_TO_PHASES = {
    "growing": {"Growth", "Amplification"},
    "peaking": {"Peak"},
    "declining": {"Decline"},
    "emerging": {"Emergence"},
}


def generate_lifecycle_cases(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    cases = []
    classes = ["growing", "peaking", "declining", "emerging"]
    for c in range(int(cfg["n_cases"])):
        cls = classes[c % 4] if c < 4 else rng.choice(classes)
        days = _ri(rng, cfg["days"])
        peak_v = _ri(rng, cfg["peak_volume"])
        counts = [0] * days
        if cls == "emerging":
            days = rng.randint(2, 6)
            counts = [0] * days
            total = rng.randint(3, 9)
            for _ in range(total):
                counts[rng.randrange(days)] += 1
            counts[0] = max(counts[0], 1)
            counts[-1] = max(counts[-1], 1)
        else:
            if cls == "growing":
                peak_idx = days - 1
            elif cls == "peaking":
                peak_idx = days - 1 - rng.randint(1, 2)
            else:
                peak_idx = rng.randint(max(1, days // 5), max(1, days // 2))
            for d in range(days):
                if d <= peak_idx:
                    frac = (d + 1) / (peak_idx + 1)
                    counts[d] = max(1, int(round(peak_v * frac * rng.uniform(0.6, 0.9))))
                else:
                    decay = (days - d) / max(1, days - peak_idx)
                    counts[d] = max(1, int(round(peak_v * decay * rng.uniform(0.3, 0.7))))
            counts[peak_idx] = max(counts) + rng.randint(1, 3)
        day0 = BASE_TIME + timedelta(days=100 + 2 * c)
        docs = []
        for d, n in enumerate(counts):
            for _ in range(n):
                ts = day0 + timedelta(days=d, seconds=rng.uniform(1, 86399))
                off = rng.choice([0, 0, 5.5, -8, 9, 12])
                docs.append({
                    "id": len(docs) + 1, "text": "narrative document",
                    "published_at": ts.astimezone(timezone(timedelta(hours=off))),
                    "collected_at": day0 + timedelta(days=days + 3, seconds=rng.uniform(0, 3600)),
                    "_utc": ts,
                })
        rng.shuffle(docs)
        cases.append({"case_id": f"L{c:03d}", "class": cls, "daily_counts": counts, "day0": day0, "docs": docs})
    return cases


# ---------------------------------------------------------------------------
# 7. Theme worlds (unrelated narratives sharing surface keywords)
# ---------------------------------------------------------------------------

def generate_theme_worlds(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    worlds = []
    fams = list(cfg["families"])
    for w in range(int(cfg["n_worlds"])):
        chosen = rng.sample(fams, k=min(len(fams), int(cfg["families_per_world"])))
        docs = []
        labels = {}
        frac = _u(rng, cfg["domain_word_fraction"])
        for fam in chosen:
            shared = THEME_FAMILIES[fam]["shared"]
            for nname, dwords in THEME_FAMILIES[fam]["narratives"].items():
                for _ in range(_ri(rng, cfg["docs_per_narrative"])):
                    n_words = rng.randint(12, 20)
                    toks = []
                    for _t in range(n_words):
                        r = rng.random()
                        if r < frac:
                            toks.append(rng.choice(dwords))
                        elif r < frac + (1 - frac) * 0.35:
                            toks.append(rng.choice(shared))
                        else:
                            toks.append(rng.choice(FILLER))
                    if not any(t in shared for t in toks):
                        toks[rng.randrange(len(toks))] = rng.choice(shared)
                    did = len(docs) + 1
                    docs.append({"id": did, "text": " ".join(toks), "platform": rng.choice(PLATFORMS[:4]),
                                 "author": f"u{rng.randint(1, 500)}",
                                 "published_at": BASE_TIME + timedelta(hours=rng.uniform(0, 200))})
                    labels[did] = nname
        rng.shuffle(docs)
        worlds.append({"world_id": f"W{w:02d}", "families": chosen, "docs": docs, "labels": labels,
                       "domain_word_fraction": round(frac, 3)})
    return worlds


# ---------------------------------------------------------------------------
# 8. Network graphs (disconnected components with planted communities)
# ---------------------------------------------------------------------------
# Each component is either one dense block or (size >= 8) two dense blocks joined by a single
# bridge edge (two planted communities). Interactions become "@mention" posts; repeated
# interactions raise edge weights. Isolated accounts post without mentions.

def generate_network_graphs(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    graphs = []
    for g in range(int(cfg["n_graphs"])):
        docs = []
        components: List[List[str]] = []
        communities: Dict[str, str] = {}
        p = _u(rng, cfg["intra_edge_prob"])

        def block_edges(nodes: List[str]) -> List[Tuple[str, str]]:
            edges = [(nodes[i], nodes[i + 1]) for i in range(len(nodes) - 1)]  # spanning path
            for i in range(len(nodes)):
                for j in range(i + 2, len(nodes)):
                    if rng.random() < p:
                        edges.append((nodes[i], nodes[j]))
            return edges

        for c in range(_ri(rng, cfg["components"])):
            size = _ri(rng, cfg["component_size"])
            nodes = [f"g{g:02d}c{c}n{i:02d}" for i in range(size)]
            components.append(nodes)
            if size >= 8:
                half = size // 2
                b1, b2 = nodes[:half], nodes[half:]
                edges = block_edges(b1) + block_edges(b2) + [(rng.choice(b1), rng.choice(b2))]
                for n in b1:
                    communities[n] = f"c{c}a"
                for n in b2:
                    communities[n] = f"c{c}b"
            else:
                edges = block_edges(nodes)
                for n in nodes:
                    communities[n] = f"c{c}"
            for (u, v) in edges:
                for _ in range(rng.randint(1, int(cfg["max_mentions"]))):
                    a, b = (u, v) if rng.random() < 0.5 else (v, u)
                    docs.append({"id": len(docs) + 1, "author": a, "platform": "x",
                                 "text": f"{_sentence(rng, FILLER, 5, 0.0)} @{b}"})
        isolates = [f"g{g:02d}iso{i}" for i in range(_ri(rng, cfg["isolates"]))]
        for n in isolates:
            communities[n] = f"iso_{n}"
            docs.append({"id": len(docs) + 1, "author": n, "platform": "x", "text": _sentence(rng, FILLER, 6, 0.0)})
        rng.shuffle(docs)
        graphs.append({"graph_id": f"G{g:02d}", "docs": docs, "components": components + [[n] for n in isolates],
                       "communities": communities})
    return graphs


# ---------------------------------------------------------------------------
# 9. Propagation cascades
# ---------------------------------------------------------------------------
# A cascade enters platforms in a random true order with random positive lags. Collection is
# imperfect: with probability p_origin_missed the origin platform's posts made before the
# second platform's entry are not collected (collection gap), so the OBSERVED first platform
# can differ from the TRUE origin. Timestamps use mixed representations; ~5% of collected
# records carry an unparseable timestamp.

def generate_propagation_cascades(cfg: Dict[str, Any], seed: int) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    cascades = []
    for c in range(int(cfg["n_cascades"])):
        plats = rng.sample(PLATFORMS, k=_ri(rng, cfg["platforms"]))
        t = BASE_TIME + timedelta(days=200 + c, hours=rng.uniform(0, 23))
        entry: Dict[str, datetime] = {}
        for p in plats:
            entry[p] = t
            t = t + timedelta(hours=_u(rng, cfg["lag_hours"]))
        posts = []
        for p in plats:
            for k in range(_ri(rng, cfg["posts_per_platform"])):
                ts = entry[p] if k == 0 else entry[p] + timedelta(hours=rng.uniform(0.01, 30))
                posts.append({"platform": p, "ts": ts})
        missed = rng.random() < float(cfg["p_origin_missed"])
        if missed and len(plats) > 1:
            posts = [x for x in posts if not (x["platform"] == plats[0] and x["ts"] < entry[plats[1]])]
        records = []
        for i, x in enumerate(posts):
            r = rng.random()
            if r < 0.05:
                val: Any = "unknown-date"
                valid = False
            elif r < 0.30:
                val = x["ts"].isoformat()
                valid = True
            elif r < 0.55:
                val = x["ts"].astimezone(timezone(timedelta(hours=rng.choice([-5, 3, 8]))))
                valid = True
            else:
                val = x["ts"]
                valid = True
            records.append({"id": i + 1, "platform": x["platform"], "published_at": val, "text": "cascade content",
                            "_utc": x["ts"], "_valid": valid})
        rng.shuffle(records)
        cascades.append({"cascade_id": f"P{c:03d}", "true_order": plats, "true_origin": plats[0],
                         "origin_missed": missed and len(plats) > 1, "records": records})
    return cascades


# ---------------------------------------------------------------------------
# 10. Robustness base records
# ---------------------------------------------------------------------------

def generate_robustness_base(seed: int, n: int = 12) -> List[Dict[str, Any]]:
    rng = _rng(seed)
    vocab = TOPIC_VOCABS["shipping"]
    return [
        {"id": i + 1, "author": f"acct_{rng.randint(1, 99)}", "platform": rng.choice(PLATFORMS),
         "text": _sentence(rng, vocab, rng.randint(10, 20)) + " #portwatch @acct_1",
         "published_at": BASE_TIME + timedelta(hours=rng.uniform(0, 240)),
         "source_name": f"src_{rng.randint(1, 5)}"}
        for i in range(n)
    ]
