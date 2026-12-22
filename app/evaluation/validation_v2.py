"""
Analytical Validation Beta v2 - evaluation suites.

Every suite:
1. draws data from app.evaluation.ground_truth_generator (labels come from the generative
   process, never from detector output);
2. runs the REAL platform function with its DEFAULT parameters (nothing is tuned here);
3. returns ``headline`` metrics keyed exactly as in validation_spec.THRESHOLDS, each with an
   explicit numerator/denominator and a 95% CI where meaningful, plus concrete false-positive
   / false-negative examples for human examination.

Databases: suites that need persistence use a fresh ``sqlite:///:memory:`` engine per world.
"""

from __future__ import annotations

import json
import math
import traceback
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.database.models import Base, Document, DocumentAppearance, Evidence, Investigation, Source
from app.evaluation import ground_truth_generator as gen
from app.evaluation.stats import (
    cluster_bootstrap,
    confusion_metrics,
    f1_from_counts,
    pairwise_cluster_scores,
    proportion,
    purity,
)
from app.evaluation.validation_spec import ALARM_STATUSES, GROUP_FLAG_MIN_MEMBER_FRACTION

MAX_EXAMPLES = 5


def _temp_session() -> Session:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)()


def _value(v: Any, n: Optional[int] = None, note: Optional[str] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"value": v, "denominator": n, "ci95": None}
    if note:
        out["note"] = note
    return out


def _public(records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Strip generator-private keys (prefixed with '_') before handing records to a detector."""
    return [{k: v for k, v in r.items() if not k.startswith("_")} for r in records]


def _to_utc(val: Any) -> Optional[datetime]:
    """Ground-truth timestamp interpretation: aware -> UTC; naive -> assumed UTC; else None."""
    if isinstance(val, datetime):
        return val.astimezone(timezone.utc) if val.tzinfo else val.replace(tzinfo=timezone.utc)
    if isinstance(val, str) and val:
        try:
            dt = datetime.fromisoformat(val.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    return None


# =============================================================================
# 1. Coordination
# =============================================================================
def run_coordination_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.network.coordination import detect_coordination_patterns

    worlds = gen.generate_coordination_worlds(cfg, seed)
    units = []
    group_rows = []
    fp_examples: List[Dict[str, Any]] = []
    fn_examples: List[Dict[str, Any]] = []
    fp_by_role: Counter = Counter()
    neg_by_role: Counter = Counter()

    for w in worlds:
        gen_docs = w["docs"]
        res = detect_coordination_patterns(gen_docs)  # default parameters, never tuned
        flagged = set(res.get("participating_accounts", []))
        tp = fp = tn = fn = 0
        for handle, meta in w["accounts"].items():
            hit = handle in flagged
            if meta["coordinated"]:
                tp += hit
                fn += (not hit)
            else:
                fp += hit
                tn += (not hit)
                neg_by_role[meta["role"]] += 1
                if hit:
                    fp_by_role[meta["role"]] += 1
        for g in w["groups"]:
            n_hit = sum(1 for m in g["members"] if m in flagged)
            frac = n_hit / len(g["members"])
            is_flagged = frac >= GROUP_FLAG_MIN_MEMBER_FRACTION
            group_rows.append({"world": w["world_id"], "group_id": g["group_id"], "kind": g["kind"],
                               "coordinated": g["coordinated"], "flagged": is_flagged,
                               "member_fraction_flagged": round(frac, 3), "size": len(g["members"]),
                               "params": g["params"]})
            posts = [d for d in gen_docs if d["author"] in set(g["members"])]
            if not g["coordinated"] and is_flagged and len(fp_examples) < MAX_EXAMPLES:
                posts.sort(key=lambda d: d["published_at"])
                fp_examples.append({
                    "world": w["world_id"], "group": g["group_id"], "kind": g["kind"],
                    "members_flagged": f"{n_hit}/{len(g['members'])}",
                    "first_posts": [{"author": d["author"], "t": d["published_at"].isoformat(), "text": d["text"][:110]} for d in posts[:3]],
                })
            if g["coordinated"] and not is_flagged and len(fn_examples) < MAX_EXAMPLES:
                posts.sort(key=lambda d: d["published_at"])
                fn_examples.append({
                    "world": w["world_id"], "group": g["group_id"], "kind": g["kind"],
                    "members_flagged": f"{n_hit}/{len(g['members'])}", "params": g["params"],
                    "first_posts": [{"author": d["author"], "t": d["published_at"].isoformat(), "text": d["text"][:110]} for d in posts[:3]],
                })
        units.append({"world": w["world_id"], "tp": tp, "fp": fp, "tn": tn, "fn": fn,
                      "has_positive": w["has_positive"], "alarm": res.get("overall_status") in ALARM_STATUSES,
                      "status": res.get("overall_status")})

    TP = sum(u["tp"] for u in units); FP = sum(u["fp"] for u in units)
    TN = sum(u["tn"] for u in units); FN = sum(u["fn"] for u in units)
    acct = confusion_metrics(TP, FP, TN, FN)
    acct["f1"]["ci95"] = cluster_bootstrap(units, lambda s: f1_from_counts(sum(u["tp"] for u in s), sum(u["fp"] for u in s), sum(u["fn"] for u in s)), seed=seed)
    acct["f1"]["ci_method"] = "world-level cluster bootstrap (1000 resamples, percentile)"

    def grp(kind: Optional[str] = None, coordinated: Optional[bool] = None) -> Dict[str, Any]:
        rows = [r for r in group_rows if (kind is None or r["kind"] == kind) and (coordinated is None or r["coordinated"] == coordinated)]
        return proportion(sum(r["flagged"] for r in rows), len(rows))

    pos_worlds = [u for u in units if u["has_positive"]]
    neg_worlds = [u for u in units if not u["has_positive"]]
    headline = {
        "coordination.account.precision": acct["precision"],
        "coordination.account.recall": acct["recall"],
        "coordination.account.f1": acct["f1"],
        "coordination.account.fpr": acct["fpr"],
        "coordination.group.positive_recall": grp(coordinated=True),
        "coordination.group.recall.loose_jitter": grp("loose_jitter"),
        "coordination.group.recall.light_edit": grp("light_edit"),
        "coordination.group.recall.heavy_edit": grp("heavy_edit"),
        "coordination.group.negative_control_fpr": grp(coordinated=False),
        "coordination.group.fpr.wire_syndication": grp("wire_syndication"),
        "coordination.group.fpr.organic_burst": grp("organic_burst"),
        "coordination.group.fpr.organic_quote": grp("organic_quote"),
        "coordination.world.alarm_fpr": proportion(sum(u["alarm"] for u in neg_worlds), len(neg_worlds)),
        "coordination.world.alarm_recall": proportion(sum(u["alarm"] for u in pos_worlds), len(pos_worlds)),
    }
    return {
        "suite": "coordination",
        "detector": "app.network.coordination.detect_coordination_patterns (defaults: 300 s window, Jaccard >= 0.80)",
        "units": {"worlds": len(worlds), "accounts": TP + FP + TN + FN, "groups": len(group_rows)},
        "headline": headline,
        "account_confusion": {"tp": TP, "fp": FP, "tn": TN, "fn": FN},
        "group_recall_tight_exact": grp("tight_exact"),
        "false_positive_accounts_by_role": {r: {"flagged": fp_by_role[r], "of": neg_by_role[r]} for r in sorted(neg_by_role)},
        "examples": {"false_positive_groups": fp_examples, "false_negative_groups": fn_examples},
        "definitions": {
            "account level": "unit = account in a world; positive = member of a generated coordinated group; predicted positive = in participating_accounts",
            "group level": f"group flagged if >= {GROUP_FLAG_MIN_MEMBER_FRACTION:.0%} of members are in participating_accounts",
            "world alarm": f"overall_status in {list(ALARM_STATUSES)}",
        },
    }


# =============================================================================
# 2. Duplicate / syndication
# =============================================================================
def run_syndication_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.ingestion.reconciler import ingest_or_reconcile_record
    from app.nlp.syndication import analyze_cross_source_syndication, compute_jaccard_similarity

    worlds = gen.generate_syndication_worlds(cfg, seed)
    ing = Counter()
    cl_tp = cl_fp = cl_fn = cl_tn = 0
    cat_ok = cat_n = exact_rec_ok = 0
    corr_errors = []
    merge_examples: List[Dict[str, Any]] = []
    split_examples: List[Dict[str, Any]] = []
    cat_examples: List[Dict[str, Any]] = []
    units = []
    apps_total = apps_recorded = 0

    for w in worlds:
        apps = w["appearances"]
        # --- A. Real ingestion path (content-hash dedup) -------------------------
        session = _temp_session()
        try:
            sources: Dict[str, Source] = {}
            doc_of: Dict[int, int] = {}
            for a in apps:
                src = sources.get(a["source_name"])
                if src is None:
                    src = Source(name=a["source_name"], platform=a["platform"], source_type="news")
                    session.add(src)
                    session.flush()
                    sources[a["source_name"]] = src
                doc, _app, _n, _na = ingest_or_reconcile_record(session, {
                    "text": a["text"], "author": a["source_name"], "platform": a["platform"],
                    "published_at": a["published_at"], "metadata": {},
                }, src)
                doc_of[a["appearance_key"]] = doc.id
            session.commit()
            apps_total += len(apps)
            apps_recorded += session.query(DocumentAppearance).count()
        finally:
            session.close()
        for i in range(len(apps)):
            for j in range(i + 1, len(apps)):
                a, b = apps[i], apps[j]
                same_doc = doc_of[a["appearance_key"]] == doc_of[b["appearance_key"]]
                identical = a["text"] == b["text"]
                same_story = a["story_id"] == b["story_id"]
                fmt_pair = same_story and not identical and "near" not in (a["variant"], b["variant"])
                ing["merged_pairs"] += same_doc
                ing["merged_identical"] += same_doc and identical
                ing["identical_pairs"] += identical
                ing["identical_merged"] += identical and same_doc
                ing["format_pairs"] += fmt_pair
                ing["format_merged"] += fmt_pair and same_doc

        # --- B. analyze_cross_source_syndication ----------------------------------
        records = [{"appearance_key": a["appearance_key"], "text": a["text"], "source_name": a["source_name"],
                    "platform": a["platform"], "published_at": a["published_at"]} for a in apps]
        res = analyze_cross_source_syndication(records)
        pred_cluster: Dict[int, str] = {}
        cat_of: Dict[str, str] = {}
        for c in res["clusters"]:
            cat_of[c["cluster_id"]] = c["category"]
            for rec in c["appearances"]:
                pred_cluster[rec["appearance_key"]] = c["cluster_id"]
        keys = [a["appearance_key"] for a in apps]
        pw = pairwise_cluster_scores([a["story_id"] for a in apps], [pred_cluster[k] for k in keys])
        cl_tp += pw["tp"]; cl_fp += pw["fp"]; cl_fn += pw["fn"]; cl_tn += pw["tn"]
        units.append({"tp": pw["tp"], "fp": pw["fp"], "fn": pw["fn"]})
        by_story: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
        for a in apps:
            by_story[a["story_id"]].append(a)
        for sid, sapps in by_story.items():
            orig = next(x for x in sapps if x["variant"] == "original")
            cid = pred_cluster[orig["appearance_key"]]
            expected = gen.expected_syndication_category(sapps)
            got = cat_of[cid]
            cat_n += 1
            cat_ok += got == expected
            members = {k for k, v in pred_cluster.items() if v == cid}
            exact_rec_ok += members == {x["appearance_key"] for x in sapps}
            if got != expected and len(cat_examples) < MAX_EXAMPLES:
                cat_examples.append({"world": w["world_id"], "story": sid, "expected": expected, "predicted": got,
                                     "variants": [x["variant"] for x in sapps]})
            for x in sapps:
                if pred_cluster[x["appearance_key"]] != cid and len(split_examples) < MAX_EXAMPLES:
                    split_examples.append({"world": w["world_id"], "story": sid, "variant": x["variant"],
                                           "jaccard_to_original": round(compute_jaccard_similarity(orig["text"], x["text"]), 3),
                                           "original": orig["text"][:90], "copy": x["text"][:90]})
        if len(merge_examples) < MAX_EXAMPLES:
            for c in res["clusters"]:
                stories = {next(a["story_id"] for a in apps if a["appearance_key"] == r["appearance_key"]) for r in c["appearances"]}
                if len(stories) > 1:
                    merge_examples.append({"world": w["world_id"], "cluster": c["cluster_id"], "stories_merged": sorted(stories)[:4]})
                    break
        corr_errors.append(abs(res["unique_content_clusters"] - len(by_story)) / len(by_story))

    clm = confusion_metrics(cl_tp, cl_fp, cl_tn, cl_fn)
    clm["f1"]["ci95"] = cluster_bootstrap(units, lambda s: f1_from_counts(sum(u["tp"] for u in s), sum(u["fp"] for u in s), sum(u["fn"] for u in s)), seed=seed)
    clm["f1"]["ci_method"] = "world-level cluster bootstrap (1000 resamples, percentile)"
    headline = {
        "syndication.ingest_hash.pairwise_precision": proportion(ing["merged_identical"], ing["merged_pairs"]),
        "syndication.ingest_hash.exact_copy_recall": proportion(ing["identical_merged"], ing["identical_pairs"]),
        "syndication.ingest_hash.format_variant_recall": proportion(ing["format_merged"], ing["format_pairs"]),
        "syndication.cluster.pairwise_precision": clm["precision"],
        "syndication.cluster.pairwise_recall": clm["recall"],
        "syndication.cluster.pairwise_f1": clm["f1"],
        "syndication.category.accuracy": proportion(cat_ok, cat_n),
        "syndication.corroboration.mean_abs_relative_error": _value(round(float(np.mean(corr_errors)), 4), len(corr_errors),
                                                                     "mean over worlds of |predicted clusters - true stories| / true stories"),
    }
    return {
        "suite": "syndication",
        "detector": "app.ingestion.reconciler.ingest_or_reconcile_record (raw SHA-256 dedup) + app.nlp.syndication.analyze_cross_source_syndication (defaults)",
        "units": {"worlds": len(worlds), "appearances": apps_total, "stories": cat_n},
        "headline": headline,
        "appearance_preservation": proportion(apps_recorded, apps_total),
        "story_exact_recovery": proportion(exact_rec_ok, cat_n),
        "examples": {"wrongly_merged_clusters": merge_examples, "split_copies": split_examples,
                     "category_errors": cat_examples},
        "definitions": {
            "ingest pairwise precision": "pairs mapped to the same Document whose raw texts are byte-identical / pairs mapped to the same Document",
            "exact copy recall": "byte-identical pairs mapped to the same Document / byte-identical pairs",
            "format variant recall": "same-story pairs differing only by case/whitespace/punctuation/HTML mapped to the same Document / such pairs",
            "cluster pairwise": "pair positive iff both appearances derive from the same generated story",
        },
    }


# =============================================================================
# 3. Investigation scoping
# =============================================================================
def run_scoping_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.ingestion.reconciler import ingest_or_reconcile_record
    from app.investigations.scoping import get_investigation_documents, get_operational_catalog_documents

    worlds = gen.generate_scoping_worlds(cfg, seed)
    agg = Counter()
    fp_rel_examples: List[Dict[str, Any]] = []
    prov_errors: List[Dict[str, Any]] = []
    for w in worlds:
        A, B, S = w["a_id"], w["b_id"], w["s_id"]
        session = _temp_session()
        try:
            session.add_all([
                Investigation(id=A, title="Operational case A: semiconductor export controls", research_question="Export-control narratives.", status="OPEN"),
                Investigation(id=B, title="Operational case B: Baltic undersea infrastructure", research_question="Cable damage claims.", status="OPEN"),
                Investigation(id=S, title="[SYNTHETIC TEST FIXTURE] Synthetic case", research_question="SYNTHETIC TEST FIXTURE", status="OPEN"),
            ])
            news = [Source(name=f"Outlet {i}", platform="news", source_type="news") for i in range(4)]
            synth = Source(name="Synthetic Stream (SYNTHETIC / DEMONSTRATION DATA)", platform="synth_x", source_type="synthetic_social")
            session.add_all(news + [synth])
            session.flush()
            doc_of: Dict[str, int] = {}
            ev_counter = 0

            def ingest(rec: Dict[str, Any], src: Source, meta: Dict[str, Any], platform: Optional[str] = None) -> Document:
                doc, _a, _n, _na = ingest_or_reconcile_record(session, {
                    "text": rec["text"], "author": src.name, "platform": platform or src.platform,
                    "published_at": rec["published_at"], "metadata": meta,
                }, src)
                return doc

            for i, rec in enumerate(w["records"]):
                kind = rec["kind"]
                src = news[i % len(news)]
                if kind in ("a_relevant", "a_collision"):
                    d = ingest(rec, src, {"investigation_id": A, "query": "chip export controls"})
                elif kind == "b_only":
                    d = ingest(rec, src, {"investigation_id": B, "query": "baltic cable"})
                elif kind == "shared_cross_source":
                    ingest(rec, news[0], {"investigation_id": B})
                    d = ingest(rec, news[1], {"investigation_id": A})
                elif kind == "shared_same_source_merge":
                    ingest(rec, news[2], {"investigation_id": B})
                    d = ingest(rec, news[2], {"investigation_id": A})
                elif kind == "a_evidence_only":
                    d = ingest(rec, src, {})
                    ev_counter += 1
                    session.add(Evidence(evidence_id=f"EVID-{900000 + ev_counter:06d}", investigation_id=A,
                                         document_id=d.id, excerpt=rec["text"][:200]))
                elif kind == "a_synthetic":
                    text_marked = dict(rec, text=("[SYNTHETIC DATA] " + rec["text"]) if i % 2 else rec["text"])
                    d = ingest(text_marked, synth, {"investigation_id": A}, platform="synth_x")
                elif kind == "malformed_metadata":
                    d = ingest(rec, src, {})
                    bad = [f"investigation_id: {A}", json.dumps([{"investigation_id": A}]), '{"investigation_id": %d' % A][rec["malformed_variant"]]
                    session.add(DocumentAppearance(document_id=d.id, source_id=src.id, platform="news", author="x", raw_metadata=bad))
                else:  # unscoped
                    d = ingest(rec, src, {})
                doc_of[rec["key"]] = d.id
            # synthetic investigation's own synthetic fixture docs
            for k in range(3):
                d = ingest({"text": f"[SYNTHETIC DATA #{k}] fixture observation {w['world_id']} {k}",
                            "published_at": gen.BASE_TIME}, synth, {"investigation_id": S}, platform="synth_x")
                doc_of[f"S{k}"] = d.id
            session.commit()

            pred_A = {d.id for d in get_investigation_documents(session, A)}
            pred_B = {d.id for d in get_investigation_documents(session, B)}
            pred_S = {d.id for d in get_investigation_documents(session, S)}
            catalog = {d.id for d in get_operational_catalog_documents(session, limit=None)}
            kinds = {r["key"]: r["kind"] for r in w["records"]}
            gt_A = {doc_of[k] for k, kd in kinds.items() if gen.SCOPING_KINDS[kd][0]}
            gt_B = {doc_of[k] for k, kd in kinds.items() if gen.SCOPING_KINDS[kd][2]}
            relevant = {doc_of[k] for k, kd in kinds.items() if gen.SCOPING_KINDS[kd][1]}
            b_only = {doc_of[k] for k, kd in kinds.items() if kd == "b_only"}
            a_only = {doc_of[k] for k, kd in kinds.items() if gen.SCOPING_KINDS[kd][0] and not gen.SCOPING_KINDS[kd][2]}
            synthetic = {doc_of[k] for k, kd in kinds.items() if kd == "a_synthetic"} | {doc_of[f"S{k}"] for k in range(3)}
            gt_S = {doc_of[f"S{k}"] for k in range(3)}

            agg["tp"] += len(pred_A & gt_A); agg["fp"] += len(pred_A - gt_A); agg["fn"] += len(gt_A - pred_A)
            agg["b_tp"] += len(pred_B & gt_B); agg["b_fp"] += len(pred_B - gt_B); agg["b_fn"] += len(gt_B - pred_B)
            agg["s_correct"] += pred_S == gt_S; agg["s_n"] += 1
            agg["leak_B_into_A"] += len(pred_A & b_only)
            agg["leak_A_into_B"] += len(pred_B & a_only)
            agg["synthetic_leaks"] += len(pred_A & synthetic) + len(pred_B & synthetic) + len(catalog & synthetic)
            agg["scoped"] += len(pred_A); agg["scoped_relevant"] += len(pred_A & relevant)
            id_to_key = {v: k for k, v in doc_of.items()}
            for d_id in sorted(pred_A - relevant):
                if len(fp_rel_examples) < MAX_EXAMPLES:
                    doc = session.get(Document, d_id)
                    fp_rel_examples.append({"world": w["world_id"], "kind": kinds.get(id_to_key[d_id]), "text": doc.text[:100]})
            for d_id in sorted((pred_A ^ gt_A) | (pred_B ^ gt_B)):
                if len(prov_errors) < MAX_EXAMPLES:
                    prov_errors.append({"world": w["world_id"], "doc": d_id, "kind": kinds.get(id_to_key.get(d_id, ""), id_to_key.get(d_id))})
        finally:
            session.close()

    headline = {
        "scoping.provenance.precision": proportion(agg["tp"], agg["tp"] + agg["fp"]),
        "scoping.provenance.recall": proportion(agg["tp"], agg["tp"] + agg["fn"]),
        "scoping.cross_investigation_leaks": _value(agg["leak_B_into_A"] + agg["leak_A_into_B"], None,
                                                    "count of documents leaking B->A plus A->B (ids chosen so B's id textually contains A's)"),
        "scoping.synthetic_leaks": _value(agg["synthetic_leaks"], None, "synthetic docs in operational scopes or operational catalog"),
        "scoping.relevance.precision": proportion(agg["scoped_relevant"], agg["scoped"]),
    }
    return {
        "suite": "scoping",
        "detector": "app.investigations.scoping.get_investigation_documents / get_operational_catalog_documents via real ingestion (app.ingestion.reconciler)",
        "units": {"worlds": len(worlds), "documents_scoped_A": agg["scoped"]},
        "headline": headline,
        "investigation_B_precision": proportion(agg["b_tp"], agg["b_tp"] + agg["b_fp"]),
        "investigation_B_recall": proportion(agg["b_tp"], agg["b_tp"] + agg["b_fn"]),
        "synthetic_investigation_exact_scope": proportion(agg["s_correct"], agg["s_n"]),
        "examples": {"scoped_but_irrelevant": fp_rel_examples, "provenance_errors": prov_errors},
        "definitions": {
            "provenance ground truth": "which investigation(s) the generator ingested the record for (collection metadata, multi-investigation merges, evidence attachment); synthetic and malformed-metadata records are out of operational scope",
            "relevance ground truth": "generator topic label: keyword-collision records (potato/casino chips collected by the query 'chip export controls') are IRRELEVANT",
            "note": "provenance scoping is a plumbing check (metadata parsing, LIKE prefilter, merges, synthetic filtering); relevance is the analytically meaningful property",
        },
    }


# =============================================================================
# 4. Citations / grounding
# =============================================================================
def run_citation_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.evidence.citations import extract_citations, sanitize_citations, validate_citations

    worlds = gen.generate_citation_worlds(cfg, seed)
    tp = fp = tn = fn = 0
    per_type = defaultdict(lambda: [0, 0])
    label_ok = label_n = 0
    san_ok = san_n = 0
    look_n = look_survived = 0
    errors: List[Dict[str, Any]] = []
    for w in worlds:
        session = _temp_session()
        try:
            session.add_all([Investigation(id=3, title="Case A", research_question="q", status="OPEN"),
                             Investigation(id=2, title="Case B", research_question="q", status="OPEN")])
            for t in w["registry"]["A"]:
                session.add(Evidence(evidence_id=t, investigation_id=3, excerpt="excerpt A"))
            for t in w["registry"]["B"]:
                session.add(Evidence(evidence_id=t, investigation_id=2, excerpt="excerpt B"))
            for t in w["registry"]["unassigned"]:
                session.add(Evidence(evidence_id=t, investigation_id=None, excerpt="catalog excerpt"))
            session.commit()
            for s in w["syntheses"]:
                val = validate_citations(session, s["text"], authorized_tokens=w["authorized_tokens"], investigation_id=3)
                for c in s["citations"]:
                    should_accept = gen.CITATION_TYPES[c["type"]]
                    accepted = c["token"] in val["valid_citations"]
                    rejected = c["token"] in val["invalid_citations"]
                    per_type[c["type"]][1] += 1
                    correct = accepted if should_accept else rejected
                    per_type[c["type"]][0] += correct
                    if should_accept:
                        tn += accepted; fp += (not accepted)
                    else:
                        tp += rejected; fn += (not rejected)
                    if not correct and len(errors) < MAX_EXAMPLES:
                        errors.append({"synthesis": s["synthesis_id"], "token": c["token"], "type": c["type"],
                                       "expected": "accept" if should_accept else "reject",
                                       "observed": "accept" if accepted else ("reject" if rejected else "not_extracted")})
                    if not should_accept and rejected:
                        label_n += 1
                        if c["type"].startswith("fabricated"):
                            label_ok += c["token"] in val["invented_citations"]
                        elif c["type"].startswith("cross_case"):
                            label_ok += c["token"] in val["cross_investigation_citations"]
                        else:
                            label_ok += c["token"] in val["unauthorized_citations"]
                sanitized, _ = sanitize_citations(s["text"], val["invalid_citations"])
                remaining = set(extract_citations(sanitized))
                valid_tokens = {c["token"] for c in s["citations"] if gen.CITATION_TYPES[c["type"]]}
                san_n += 1
                san_ok += (not (remaining & set(val["invalid_citations"]))) and valid_tokens <= remaining
                for lk in s["lookalikes"]:
                    look_n += 1
                    look_survived += lk["text"] in sanitized
        finally:
            session.close()
    cm = confusion_metrics(tp, fp, tn, fn)
    headline = {
        "citations.invalid_rejection_recall": cm["recall"],
        "citations.valid_acceptance_rate": proportion(tn, tn + fp),
        "citations.sanitization_correct_rate": proportion(san_ok, san_n),
    }
    return {
        "suite": "citations",
        "detector": "app.evidence.citations.validate_citations(authorized_tokens=..., investigation_id=3) + sanitize_citations",
        "units": {"worlds": len(worlds), "syntheses": san_n, "citations": tp + fp + tn + fn},
        "headline": headline,
        "confusion_matrix": {"positive_class": "citation that must be rejected", "tp_rejected_invalid": tp,
                             "fn_accepted_or_missed_invalid": fn, "fp_rejected_valid": fp, "tn_accepted_valid": tn},
        "precision_of_rejections": cm["precision"],
        "per_type_correct": {k: proportion(v[0], v[1]) for k, v in sorted(per_type.items())},
        "rejection_reason_label_accuracy": proportion(label_ok, label_n),
        "lookalike_tokens_surviving_sanitization": proportion(look_survived, look_n),
        "examples": {"mislabelled_citations": errors},
        "definitions": {
            "policy (from validate_citations docstring)": "valid iff in authorized_tokens AND present in Evidence registry AND not attached to a different investigation (unassigned catalog evidence allowed)",
            "lookalikes": "non-canonical strings such as 'evid-123456', 'EVID 123456', 'EVID-12345', non-ASCII dash; not extracted by CITATION_REGEX so never sanitized (report-only)",
        },
    }


# =============================================================================
# 5. Temporal windows (detect_emerging_themes)
# =============================================================================
def _expected_window_metrics(docs: List[Dict[str, Any]], now: datetime, w: float, key: str) -> Dict[str, Any]:
    stamps = [_to_utc(d.get(key)) for d in docs]
    valid = [s for s in stamps if s is not None]
    r_cut = now - timedelta(hours=w)
    p_cut = r_cut - timedelta(hours=w)
    b_cut = p_cut - timedelta(hours=w)
    if not valid:
        return {"recent": 0, "prior": 0, "velocity": None, "velocity_status": "missing_timestamps",
                "acceleration": None, "acceleration_status": "unavailable", "total": len(docs)}
    recent = sum(1 for s in valid if s >= r_cut)
    prior = sum(1 for s in valid if p_cut <= s < r_cut)
    has_bw = min(valid) <= b_cut
    baseline = sum(1 for s in valid if b_cut <= s < p_cut) if has_bw else 0
    if prior > 0:
        vel, vs = round((recent - prior) / float(prior), 2), "measured"
    elif recent > 0:
        vel, vs = None, "newly_observed"
    else:
        vel, vs = None, "inactive"
    if has_bw and (prior > 0 or baseline > 0):
        acc, accs = float(recent - 2 * prior + baseline), "measured"
    elif has_bw:
        acc, accs = None, "insufficient_history"
    else:
        acc, accs = None, "unavailable"
    return {"recent": recent, "prior": prior, "velocity": vel, "velocity_status": vs,
            "acceleration": acc, "acceleration_status": accs, "total": len(docs)}


def run_temporal_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.nlp.themes import detect_emerging_themes

    cases = gen.generate_temporal_cases(cfg, seed)
    ok = Counter()
    n = len(cases)
    pub_vs_coll_n = pub_vs_coll_ok = 0
    examples: List[Dict[str, Any]] = []
    for c in cases:
        exp = _expected_window_metrics(c["docs"], c["reference_time"], c["window_hours"], "published_at")
        try:
            th = detect_emerging_themes(_public(c["docs"]), n_themes=1, time_window_hours=c["window_hours"],
                                        reference_time=c["reference_time"])[0]
            got = {"recent": th["recent_volume"], "prior": th["prior_volume"], "velocity": th["velocity"],
                   "velocity_status": th["velocity_status"], "acceleration": th["acceleration"],
                   "acceleration_status": th["acceleration_status"], "total": th["total_volume"]}
            err = None
        except Exception as e:  # recorded, not hidden
            got, err = {}, f"{type(e).__name__}: {e}"
        m_counts = got.get("recent") == exp["recent"] and got.get("prior") == exp["prior"] and got.get("total") == exp["total"]
        m_vel = got.get("velocity") == exp["velocity"]
        m_acc = got.get("acceleration") == exp["acceleration"]
        m_status = got.get("velocity_status") == exp["velocity_status"] and got.get("acceleration_status") == exp["acceleration_status"]
        ok["counts"] += m_counts; ok["vel"] += m_vel; ok["acc"] += m_acc; ok["status"] += m_status
        coll = _expected_window_metrics([dict(d, published_at=d["collected_at"]) for d in c["docs"]],
                                        c["reference_time"], c["window_hours"], "published_at")
        if (coll["recent"], coll["prior"]) != (exp["recent"], exp["prior"]):
            pub_vs_coll_n += 1
            pub_vs_coll_ok += m_counts
        if not (m_counts and m_vel and m_acc and m_status) and len(examples) < MAX_EXAMPLES:
            fmts = Counter(type(d["published_at"]).__name__ + (":tz" if isinstance(d["published_at"], datetime) and d["published_at"].tzinfo else "") for d in c["docs"])
            examples.append({"case": c["case_id"], "window_hours": c["window_hours"], "expected": exp, "observed": got,
                             "error": err, "timestamp_representations": dict(fmts)})

    # Probe: future-dated documents relative to reference_time (finding, not thresholded)
    now = gen.BASE_TIME + timedelta(days=400)
    probe = [{"id": i, "text": "probe", "platform": "p", "author": "a", "published_at": now - timedelta(hours=1 + i)} for i in range(5)]
    probe += [{"id": 10 + i, "text": "probe", "platform": "p", "author": "a", "published_at": now + timedelta(hours=10 + i)} for i in range(3)]
    fut = detect_emerging_themes(probe, n_themes=1, time_window_hours=24, reference_time=now)[0]

    headline = {
        "temporal.window_counts.exact_match_rate": proportion(ok["counts"], n),
        "temporal.velocity.exact_match_rate": proportion(ok["vel"], n),
        "temporal.acceleration.exact_match_rate": proportion(ok["acc"], n),
        "temporal.status.exact_match_rate": proportion(ok["status"], n),
        "temporal.publication_not_ingestion.rate": proportion(pub_vs_coll_ok, pub_vs_coll_n),
    }
    return {
        "suite": "temporal",
        "detector": "app.nlp.themes.detect_emerging_themes(n_themes=1, reference_time=...) - single cluster isolates window arithmetic from clustering",
        "units": {"cases": n},
        "headline": headline,
        "future_dated_probe": {"docs_in_last_24h": 5, "docs_after_reference_time": 3, "reported_recent_volume": fut["recent_volume"],
                               "note": "recent window has no upper bound at reference_time; future-dated records count as recent"},
        "examples": {"mismatches": examples},
        "definitions": {
            "windows": "recent=[now-w, +inf), prior=[now-2w, now-w), baseline=[now-3w, now-2w) counted only if the corpus has a record at or before now-3w (documented coverage guard)",
            "timestamps": "aware datetimes converted to UTC; naive datetimes and offset-less ISO strings assumed UTC; None/''/unparseable are missing (count toward total_volume only)",
            "publication_not_ingestion": "among cases where collection-time windows differ from publication-time windows, share where the detector matched publication-time ground truth",
        },
    }


# =============================================================================
# 6. Lifecycle (calculate_narrative_lifecycle)
# =============================================================================
def run_lifecycle_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.nlp.narratives import calculate_narrative_lifecycle

    cases = gen.generate_lifecycle_cases(cfg, seed)
    ok = Counter()
    phase_conf: Dict[str, Counter] = defaultdict(Counter)
    examples: List[Dict[str, Any]] = []
    for c in cases:
        counts = c["daily_counts"]
        peak_idx = int(np.argmax(counts))
        utc = [d["_utc"] for d in c["docs"]]
        first, last = min(utc), max(utc)
        exp = {
            "peak_timestamp": (c["day0"] + timedelta(days=peak_idx)).strftime("%Y-%m-%d"),
            "peak_volume": int(counts[peak_idx]),
            "total_volume": len(c["docs"]),
            "first_observed": first, "latest_observed": last,
            "duration_days": round((last - first).total_seconds() / 86400.0, 1),
            "acceleration": round(float(np.diff(counts)[-1] - np.diff(counts)[-2]), 2) if len(counts) >= 3 else 0.0,
        }
        try:
            lc = calculate_narrative_lifecycle(_public(c["docs"]))
            err = None
        except Exception as e:
            lc, err = {}, f"{type(e).__name__}: {e}"
        f_ok = (
            lc.get("total_volume") == exp["total_volume"]
            and lc.get("first_observed") is not None and _to_utc(lc["first_observed"]) == exp["first_observed"]
            and lc.get("latest_observed") is not None and _to_utc(lc["latest_observed"]) == exp["latest_observed"]
            and lc.get("duration_days") == exp["duration_days"]
            and lc.get("acceleration") == exp["acceleration"]
        )
        p_ok = lc.get("peak_timestamp") == exp["peak_timestamp"]
        v_ok = lc.get("peak_volume") == exp["peak_volume"]
        ph = lc.get("lifecycle_phase", "ERROR")
        ph_ok = ph in gen.LIFECYCLE_CLASS_TO_PHASES[c["class"]]
        phase_conf[c["class"]][ph] += 1
        ok["formula"] += f_ok; ok["peak"] += p_ok; ok["vol"] += v_ok; ok["phase"] += ph_ok
        if not (f_ok and p_ok and v_ok and ph_ok) and len(examples) < MAX_EXAMPLES:
            examples.append({"case": c["case_id"], "class": c["class"], "daily_counts": counts,
                             "expected_peak": exp["peak_timestamp"], "observed_peak": lc.get("peak_timestamp"),
                             "observed_phase": ph, "error": err})
    n = len(cases)
    headline = {
        "lifecycle.peak_day.accuracy": proportion(ok["peak"], n),
        "lifecycle.peak_volume.accuracy": proportion(ok["vol"], n),
        "lifecycle.formula_fields.accuracy": proportion(ok["formula"], n),
        "lifecycle.phase_vs_generative.accuracy": proportion(ok["phase"], n),
    }
    return {
        "suite": "lifecycle",
        "detector": "app.nlp.narratives.calculate_narrative_lifecycle (daily UTC bins)",
        "units": {"cases": n},
        "headline": headline,
        "phase_confusion": {k: dict(v) for k, v in sorted(phase_conf.items())},
        "examples": {"mismatches": examples},
        "definitions": {
            "peak day": "UTC calendar day with the maximum generated count (first occurrence on ties)",
            "formula fields": "total, first/latest observed (UTC), duration_days, acceleration=diff[-1]-diff[-2] of the daily series",
            "phase validity": "label agrees with the generative trajectory class (growing->Growth/Amplification, peaking->Peak, declining->Decline, emerging(<10 docs)->Emergence)",
            "publication vs ingestion": "collection timestamps are all ~3 days after the last publication day; a detector using them would report a different peak day",
        },
    }


# =============================================================================
# 7. Themes / narratives with colliding terminology
# =============================================================================
def run_theme_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from sklearn.metrics import adjusted_rand_score, normalized_mutual_info_score

    from app.nlp.themes import detect_emerging_themes

    worlds = gen.generate_theme_worlds(cfg, seed)
    rows = []
    worst: Optional[Dict[str, Any]] = None
    merged = pairs = 0
    for w in worlds:
        k = len(set(w["labels"].values()))
        out = {}
        for mode, n_themes in (("oracle_k", k), ("default_k", 5)):
            themes = detect_emerging_themes(w["docs"], n_themes=n_themes, time_window_hours=72)
            pred = {}
            for th in themes:
                for did in th.get("document_ids", []):
                    pred[did] = th["cluster_id"]
            ids = [d["id"] for d in w["docs"]]
            t_lab = [w["labels"][i] for i in ids]
            p_lab = [pred.get(i, -1) for i in ids]
            out[mode] = {"nmi": round(float(normalized_mutual_info_score(t_lab, p_lab)), 4),
                         "ari": round(float(adjusted_rand_score(t_lab, p_lab)), 4),
                         "purity": purity(t_lab, p_lab), "themes": themes, "pred": pred}
        o = out["oracle_k"]
        maj = {}
        for nname in set(w["labels"].values()):
            members = [i for i, l in w["labels"].items() if l == nname]
            maj[nname] = Counter(o["pred"].get(i, -1) for i in members).most_common(1)[0][0]
        for fam in w["families"]:
            names = list(gen.THEME_FAMILIES[fam]["narratives"])
            for i in range(len(names)):
                for j in range(i + 1, len(names)):
                    pairs += 1
                    merged += maj[names[i]] == maj[names[j]]
        rows.append({"world": w["world_id"], "families": w["families"], "k": k, "n_docs": len(w["docs"]),
                     "domain_word_fraction": w["domain_word_fraction"],
                     "oracle_k": {m: o[m] for m in ("nmi", "ari", "purity")},
                     "default_k": {m: out["default_k"][m] for m in ("nmi", "ari", "purity")}})
        if worst is None or o["nmi"] < worst["nmi"]:
            table: Dict[str, Counter] = defaultdict(Counter)
            for i, l in w["labels"].items():
                table[l][o["pred"].get(i, -1)] += 1
            worst = {"world": w["world_id"], "nmi": o["nmi"],
                     "true_x_predicted": {l: dict(c) for l, c in sorted(table.items())},
                     "cluster_keywords": {th["cluster_id"]: th["keywords"][:5] for th in o["themes"]}}

    def mean_stat(mode: str, metric: str) -> Callable[[List[Dict[str, Any]]], float]:
        return lambda s: float(np.mean([r[mode][metric] for r in s]))

    def m(mode: str, metric: str) -> Dict[str, Any]:
        return {"value": round(mean_stat(mode, metric)(rows), 4), "denominator": len(rows),
                "ci95": cluster_bootstrap(rows, mean_stat(mode, metric), seed=seed),
                "ci_method": "world-level bootstrap of the mean", "unit": "mean over worlds"}

    headline = {
        "themes.oracle_k.nmi": m("oracle_k", "nmi"),
        "themes.oracle_k.purity": m("oracle_k", "purity"),
        "themes.oracle_k.collision_merge_rate": proportion(merged, pairs),
        "themes.default_k.nmi": m("default_k", "nmi"),
    }
    return {
        "suite": "themes",
        "detector": "app.nlp.themes.detect_emerging_themes (TF-IDF+SVD embeddings, MiniBatchKMeans) - cluster membership from additive document_ids field",
        "units": {"worlds": len(worlds), "documents": sum(r["n_docs"] for r in rows)},
        "headline": headline,
        "oracle_k_ari": m("oracle_k", "ari"),
        "per_world": rows,
        "examples": {"worst_world": worst},
        "definitions": {
            "oracle_k": "n_themes set to the true number of narratives (an advantage the analyst does not have)",
            "default_k": "n_themes=5 as used by the API/dashboard",
            "collision merge rate": "share of same-family narrative pairs (sharing surface keywords) whose majority predicted clusters coincide",
        },
    }


# =============================================================================
# 8. Network metrics on disconnected graphs
# =============================================================================
def _pagerank_reference(G: Any) -> Dict[Any, float]:
    import networkx as nx

    nodes = list(G.nodes())
    M = np.asarray(nx.google_matrix(G, nodelist=nodes, weight="weight", alpha=0.85))
    vals, vecs = np.linalg.eig(M.T)
    v = np.real(vecs[:, int(np.argmax(np.real(vals)))])
    v = v / v.sum()
    return dict(zip(nodes, v))


def run_network_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    import networkx as nx
    from sklearn.metrics import normalized_mutual_info_score

    from app.network.centrality import calculate_centralities
    from app.network.communities import detect_communities
    from app.network.graph_builder import build_network_graph

    graphs = gen.generate_network_graphs(cfg, seed)
    errs: Dict[str, List[float]] = defaultdict(list)
    pure = comm_total = 0
    nmis = []
    fallbacks = 0
    eig_examples: List[Dict[str, Any]] = []
    minor_nodes = minor_zero = 0
    for g in graphs:
        G = build_network_graph(g["docs"], include_hashtags=False, include_domains=False)
        app = calculate_centralities(G)
        comps = sorted(nx.connected_components(G), key=len, reverse=True)
        for comp in comps[1:]:
            for n in comp:
                if G.degree(n) > 0:
                    minor_nodes += 1
                    minor_zero += app["eigenvector"][n] < 1e-3
        H = G.copy()
        for u, v, d in H.edges(data=True):
            d["dist"] = 1.0 / float(d.get("weight", 1.0))
        refs = {
            "degree": nx.degree_centrality(G),
            "closeness": nx.closeness_centrality(G),
            "pagerank": _pagerank_reference(G),
            "betweenness_strength": nx.betweenness_centrality(H, weight="dist"),
            "betweenness_unweighted": nx.betweenness_centrality(G),
            "betweenness_weight_as_distance": nx.betweenness_centrality(G, weight="weight"),
        }
        try:
            refs["eigenvector_numpy"] = nx.eigenvector_centrality_numpy(G, weight="weight")
        except Exception:
            refs["eigenvector_numpy"] = None
        try:
            nx.eigenvector_centrality(G, max_iter=300, weight="weight")
        except Exception:
            fallbacks += 1
        for key, metric in (("degree", "degree"), ("closeness", "closeness"), ("pagerank", "pagerank"),
                            ("betweenness_strength", "betweenness"), ("betweenness_unweighted", "betweenness"),
                            ("betweenness_weight_as_distance", "betweenness"), ("eigenvector_numpy", "eigenvector")):
            ref = refs[key]
            if ref is None:
                continue
            e = max(abs(app[metric][n] - ref[n]) for n in G.nodes())
            errs[key].append(e)
            if key == "eigenvector_numpy" and e > 1e-3 and len(eig_examples) < 3:
                worst_n = max(G.nodes(), key=lambda n: abs(app[metric][n] - ref[n]))
                eig_examples.append({"graph": g["graph_id"], "components": nx.number_connected_components(G),
                                     "node": worst_n, "app": app[metric][worst_n], "reference": round(ref[worst_n], 4)})
        comm = detect_communities(G)
        comp_of = {}
        for ci, comp in enumerate(nx.connected_components(G)):
            for n in comp:
                comp_of[n] = ci
        for members in comm["community_members"].values():
            comm_total += 1
            pure += len({comp_of[n] for n in members}) == 1
        nodes = list(G.nodes())
        nmis.append(float(normalized_mutual_info_score([g["communities"][n] for n in nodes],
                                                       [comm["node_to_community"][n] for n in nodes])))

    def mx(key: str) -> Dict[str, Any]:
        vals = errs.get(key, [])
        return _value(round(max(vals), 6) if vals else None, len(vals), "max over graphs of max |app - reference| over nodes")

    headline = {
        "network.degree.max_abs_error": mx("degree"),
        "network.closeness.max_abs_error": mx("closeness"),
        "network.pagerank.max_abs_error": mx("pagerank"),
        "network.betweenness.max_abs_error_vs_strength_semantics": mx("betweenness_strength"),
        "network.eigenvector.max_abs_error_vs_numpy_reference": mx("eigenvector_numpy"),
        "network.communities.component_purity": proportion(pure, comm_total),
        "network.communities.nmi_vs_planted": {"value": round(float(np.mean(nmis)), 4), "denominator": len(nmis),
                                               "ci95": cluster_bootstrap(nmis, lambda s: float(np.mean(s)), seed=seed),
                                               "ci_method": "graph-level bootstrap of the mean", "unit": "mean over graphs"},
    }
    return {
        "suite": "network",
        "detector": "app.network.graph_builder + centrality.calculate_centralities + communities.detect_communities",
        "units": {"graphs": len(graphs)},
        "headline": headline,
        "betweenness_alternatives": {"unweighted": mx("betweenness_unweighted"), "weight_as_distance": mx("betweenness_weight_as_distance")},
        "eigenvector_power_iteration_fallbacks": proportion(fallbacks, len(graphs)),
        "eigenvector_zero_outside_dominant_component": proportion(minor_zero, minor_nodes),
        "eigenvector_reference_note": "networkx eigenvector_centrality_numpy raises AmbiguousSolution on disconnected graphs, so the declared reference is not computable; the supplementary rows show (a) how often power iteration fails and the app silently substitutes degree centrality and (b) how often connected nodes outside the dominant component receive ~0 eigenvector centrality",
        "examples": {"eigenvector_divergence": eig_examples},
        "definitions": {
            "references": "networkx computed independently on the same graph: degree/closeness direct; PageRank via principal eigenvector of the Google matrix; betweenness with distance=1/weight (edge weight = interaction count, i.e. tie STRENGTH); eigenvector via eigenvector_centrality_numpy",
            "component purity": "share of detected communities whose members all lie in one connected component",
        },
    }


# =============================================================================
# 9. Propagation ordering
# =============================================================================
def run_propagation_suite(cfg: Dict[str, Any], seed: int) -> Dict[str, Any]:
    from app.network.propagation import analyze_cross_platform_propagation

    cascades = gen.generate_propagation_cascades(cfg, seed)
    ok = Counter()
    lag_errs = []
    inf_by_missed = defaultdict(lambda: [0, 0])
    n_eval = 0
    examples: List[Dict[str, Any]] = []
    for c in cascades:
        valid = [r for r in c["records"] if r["_valid"]]
        if not valid:
            continue
        n_eval += 1
        first_by_p: Dict[str, datetime] = {}
        for r in valid:
            if r["platform"] not in first_by_p or r["_utc"] < first_by_p[r["platform"]]:
                first_by_p[r["platform"]] = r["_utc"]
        seq = sorted(first_by_p, key=lambda p: first_by_p[p])
        t0 = first_by_p[seq[0]]
        try:
            res = analyze_cross_platform_propagation(_public(c["records"]))
        except Exception as e:
            res = {"error": f"{type(e).__name__}: {e}"}
        got_seq = [p["platform"] for p in res.get("platform_sequence", [])]
        first_ok = res.get("first_observed_platform") == seq[0]
        seq_ok = got_seq == seq
        ok["first"] += first_ok; ok["seq"] += seq_ok
        lags = res.get("platform_time_lags", {})
        if lags:
            lag_errs.append(max(abs(lags.get(p, float("inf")) - (first_by_p[p] - t0).total_seconds() / 3600.0) for p in seq))
        else:
            lag_errs.append(float("inf"))
        inferred = res.get("first_observed_platform") == c["true_origin"]
        ok["inferred"] += inferred
        inf_by_missed[c["origin_missed"]][0] += inferred
        inf_by_missed[c["origin_missed"]][1] += 1
        ok["caveat"] += "does not establish" in (res.get("analytical_note", "") or "").lower()
        if not (first_ok and seq_ok) and len(examples) < MAX_EXAMPLES:
            examples.append({"cascade": c["cascade_id"], "expected_sequence": seq, "observed_sequence": got_seq,
                             "error": res.get("error")})
    finite = [e for e in lag_errs if math.isfinite(e)]
    headline = {
        "propagation.observed_first_platform.accuracy": proportion(ok["first"], n_eval),
        "propagation.observed_sequence.accuracy": proportion(ok["seq"], n_eval),
        "propagation.observed_lag.max_abs_error_hours": _value(round(max(lag_errs), 4) if lag_errs and len(finite) == len(lag_errs) else (None if not lag_errs else float("inf")),
                                                               len(lag_errs), "max over cascades and platforms; outputs rounded to 0.1 h"),
        "propagation.inferred_true_origin.accuracy": proportion(ok["inferred"], n_eval),
        "propagation.epistemic_caveat_present.rate": proportion(ok["caveat"], n_eval),
    }
    return {
        "suite": "propagation",
        "detector": "app.network.propagation.analyze_cross_platform_propagation",
        "units": {"cascades": n_eval},
        "headline": headline,
        "inferred_true_origin_when_origin_collected": proportion(inf_by_missed[False][0], inf_by_missed[False][1]),
        "inferred_true_origin_when_origin_missed": proportion(inf_by_missed[True][0], inf_by_missed[True][1]),
        "examples": {"ordering_mismatches": examples},
        "definitions": {
            "observed ordering": "platform order by earliest COLLECTED record with a parseable timestamp - what the detector can know",
            "inferred propagation": "whether the first observed platform equals the TRUE origin; degraded by collection gaps, which the platform cannot see",
        },
    }


# =============================================================================
# 10. Robustness to malformed / missing data
# =============================================================================
def run_robustness_suite(seed: int) -> Dict[str, Any]:
    from app.evidence.citations import validate_citations
    from app.network.centrality import calculate_centralities
    from app.network.communities import detect_communities
    from app.network.coordination import detect_coordination_patterns
    from app.network.graph_builder import build_network_graph
    from app.network.propagation import analyze_cross_platform_propagation
    from app.nlp.keywords import extract_keywords_tfidf
    from app.nlp.narratives import calculate_narrative_lifecycle
    from app.nlp.syndication import analyze_cross_source_syndication
    from app.nlp.themes import detect_emerging_themes

    base = gen.generate_robustness_base(seed)

    def with_field(i: int, **kw: Any) -> List[Dict[str, Any]]:
        out = [dict(r) for r in base]
        out[i].update(kw)
        return out

    def without(key: str) -> List[Dict[str, Any]]:
        out = [dict(r) for r in base]
        out[0].pop(key, None)
        return out

    corruptions: Dict[str, Callable[[], List[Dict[str, Any]]]] = {
        "empty_list": lambda: [],
        "single_record": lambda: [dict(base[0])],
        "ts_none": lambda: with_field(0, published_at=None),
        "ts_malformed_string": lambda: with_field(0, published_at="31/02/2026 25:61"),
        "ts_all_malformed": lambda: [dict(r, published_at="garbage") for r in base],
        "ts_mixed_naive_aware": lambda: [dict(r, published_at=r["published_at"].replace(tzinfo=None)) if i % 2 else dict(r) for i, r in enumerate(base)],
        "ts_epoch_int": lambda: with_field(0, published_at=1790000000),
        "text_none": lambda: with_field(0, text=None),
        "text_non_string": lambda: with_field(0, text=12345),
        "text_huge": lambda: with_field(0, text="cargo " * 20000),
        "text_unicode_rtl_emoji": lambda: with_field(0, text="\u0645\u064a\u0646\u0627\u0621 \U0001F6A2 port \u2066@acct_2\u2069 #\u6e2f\u53e3"),
        "missing_author": lambda: without("author"),
        "missing_platform": lambda: without("platform"),
        "missing_text": lambda: without("text"),
        "duplicate_ids": lambda: [dict(r, id=1) for r in base],
    }
    timestamp_cases = {"ts_none", "ts_malformed_string", "ts_all_malformed", "ts_mixed_naive_aware", "ts_epoch_int"}

    def net(recs: List[Dict[str, Any]]) -> Any:
        G = build_network_graph(recs)
        return calculate_centralities(G), detect_communities(G)

    functions: Dict[str, Callable[[List[Dict[str, Any]]], Any]] = {
        "detect_emerging_themes": lambda r: detect_emerging_themes(r, n_themes=2),
        "detect_coordination_patterns": detect_coordination_patterns,
        "analyze_cross_platform_propagation": analyze_cross_platform_propagation,
        "calculate_narrative_lifecycle": calculate_narrative_lifecycle,
        "analyze_cross_source_syndication": analyze_cross_source_syndication,
        "network_graph_metrics": net,
        "extract_keywords_tfidf": lambda r: extract_keywords_tfidf([x.get("text") for x in r]),
    }
    matrix = []
    for fname, fn in functions.items():
        for cname, make in corruptions.items():
            try:
                fn(make())
                matrix.append({"function": fname, "case": cname, "graceful": True})
            except Exception as e:
                tb = traceback.extract_tb(e.__traceback__)[-1]
                matrix.append({"function": fname, "case": cname, "graceful": False,
                               "error": f"{type(e).__name__}: {str(e)[:120]}", "at": f"{tb.filename.split('app/')[-1]}:{tb.lineno}"})
    session = _temp_session()
    try:
        for cname, txt in (("citations_text_none", None), ("citations_text_int", 123), ("citations_text_empty", "")):
            try:
                validate_citations(session, txt, authorized_tokens=[], investigation_id=3)
                matrix.append({"function": "validate_citations", "case": cname, "graceful": True})
            except Exception as e:
                matrix.append({"function": "validate_citations", "case": cname, "graceful": False, "error": f"{type(e).__name__}: {str(e)[:120]}"})
    finally:
        session.close()
    ts_rows = [r for r in matrix if r["case"] in timestamp_cases]
    headline = {
        "robustness.graceful_rate": proportion(sum(r["graceful"] for r in matrix), len(matrix)),
        "robustness.timestamp_cases.graceful_rate": proportion(sum(r["graceful"] for r in ts_rows), len(ts_rows)),
    }
    return {
        "suite": "robustness",
        "detector": "public analytics functions x malformed-record matrix",
        "units": {"checks": len(matrix)},
        "headline": headline,
        "failures": [r for r in matrix if not r["graceful"]],
        "definitions": {"graceful": "function returns without raising (output correctness for corrupted rows is not asserted)"},
    }


SUITES = ["coordination", "syndication", "scoping", "citations", "temporal", "lifecycle", "themes", "network", "propagation"]

SUITE_FUNCS: Dict[str, Callable[[Dict[str, Any], int], Dict[str, Any]]] = {
    "coordination": run_coordination_suite,
    "syndication": run_syndication_suite,
    "scoping": run_scoping_suite,
    "citations": run_citation_suite,
    "temporal": run_temporal_suite,
    "lifecycle": run_lifecycle_suite,
    "themes": run_theme_suite,
    "network": run_network_suite,
    "propagation": run_propagation_suite,
}
