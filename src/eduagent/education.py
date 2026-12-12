"""Dataset-level feature similarity and evidence-backed directed learning graph."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Any, Iterable

from .analysis import AnalyticalRecord

FEATURE_FIELDS = (
    "subject", "topic", "content", "annotation", "media_description", "lesson_type",
    "key_concepts", "prerequisites", "learning_outcomes", "difficulty",
)
CORRELATION_FEATURES = tuple(field for field in FEATURE_FIELDS if field != "content")


def normalize_text(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().replace("ё", "е")
    return " ".join(re.findall(r"[\w]+", value, flags=re.UNICODE))


def subject_alias_key(value: str) -> str:
    """Normalize common bilingual discipline labels without changing stored values."""
    key = normalize_text(value)
    aliases = {
        "машинное обучение": "machine_learning", "machine learning": "machine_learning",
        "машинного обучения": "machine_learning", "ml": "machine_learning",
        "наука о данных": "data_science", "data science": "data_science",
        "компьютерные науки": "computer_science", "информатика": "computer_science",
        "computer science": "computer_science", "математика": "mathematics",
        "mathematics": "mathematics", "статистика": "statistics", "statistics": "statistics",
        "физика": "physics", "physics": "physics", "биология": "biology", "biology": "biology",
        "история": "history", "history": "history", "лингвистика": "linguistics",
        "linguistics": "linguistics",
    }
    return aliases.get(key, key)


def compare_subject_labels(left: str, right: str) -> dict[str, Any]:
    """Return exact/canonical comparison, retaining original user/model strings."""
    left_key, right_key = normalize_text(left), normalize_text(right)
    left_canonical, right_canonical = subject_alias_key(left), subject_alias_key(right)
    return {"left_original": left, "right_original": right,
        "literal_match": bool(left_key and left_key == right_key),
        "canonical_match": bool(left_canonical and left_canonical == right_canonical),
        "left_canonical": left_canonical, "right_canonical": right_canonical}


def _value_tokens(value: Any) -> set[str]:
    if value is None:
        return set()
    if isinstance(value, bool):
        return {str(value).lower()}
    if isinstance(value, (list, tuple, set)):
        text = " ".join(str(item) for item in value)
    else:
        text = str(value)
    return set(normalize_text(text).split())


def _similarity(left: Any, right: Any) -> float:
    left_tokens, right_tokens = _value_tokens(left), _value_tokens(right)
    if not left_tokens and not right_tokens:
        return 1.0
    if not left_tokens or not right_tokens:
        return 0.0
    return len(left_tokens & right_tokens) / len(left_tokens | right_tokens)


def analyze_feature_importance(records: Iterable[AnalyticalRecord | dict[str, Any]]) -> dict[str, Any]:
    """Estimate each attribute's influence on pairwise similarity without labels.

    The leave-one-feature-out score is an unsupervised descriptive diagnostic, not
    supervised feature importance, causal effect, or a recommendation to discard fields.
    """
    normalized = [item if isinstance(item, AnalyticalRecord) else AnalyticalRecord.model_validate(item)
                  for item in records]
    normalized.sort(key=lambda item: item.id)
    pair_count = len(normalized) * (len(normalized) - 1) // 2
    if pair_count == 0:
        return {"status": "insufficient_material_pairs", "material_count": len(normalized),
            "pair_count": 0, "method": "mean_absolute_leave_one_feature_out_similarity_change",
            "correlation_status":"insufficient_pairs","features":[],"visualization":[]}
    influence={field:0.0 for field in FEATURE_FIELDS}
    feature_means={field:0.0 for field in FEATURE_FIELDS}
    corr={field:{"n":0,"sx":0.0,"sy":0.0,"sxx":0.0,"syy":0.0,"sxy":0.0}
          for field in CORRELATION_FEATURES}
    for left_index,left in enumerate(normalized):
      for right in normalized[left_index+1:]:
        similarities = {field: _similarity(getattr(left, field), getattr(right, field))
                        for field in FEATURE_FIELDS}
        baseline = sum(similarities.values()) / len(FEATURE_FIELDS)
        for field in FEATURE_FIELDS:
            remaining = [value for name, value in similarities.items() if name != field]
            without = sum(remaining) / len(remaining)
            influence[field]+=abs(baseline-without)
            feature_means[field]+=similarities[field]
        # A separately computed text-only content similarity is the descriptive reference.
        # It is not statistically independent: other fields may have been derived
        # from this same source text and must be interpreted with that limitation.
        # The content field itself is excluded to avoid correlating a feature with
        # a target that is mathematically defined by that same feature.
        target=_similarity(left.content,right.content)
        for field in CORRELATION_FEATURES:
            value=similarities[field]; sums=corr[field]
            sums["n"]+=1;sums["sx"]+=value;sums["sy"]+=target
            sums["sxx"]+=value*value;sums["syy"]+=target*target;sums["sxy"]+=value*target
    rows=[]
    for field in FEATURE_FIELDS:
        sums=corr.get(field)
        rho=None;status="not_applicable_self_reference" if field=="content" else "insufficient_pairs"
        if sums is not None and sums["n"]>=2:
            n=sums["n"];vx=sums["sxx"]-sums["sx"]**2/n;vy=sums["syy"]-sums["sy"]**2/n
            if vx>1e-15 and vy>1e-15:
                rho=(sums["sxy"]-sums["sx"]*sums["sy"]/n)/(vx*vy)**0.5
                rho=max(-1.0,min(1.0,rho));status="computed"
            else:status="undefined_constant_or_zero_variance"
        rows.append({"attribute":field,"mean_similarity_change_when_omitted":influence[field]/pair_count,
            "mean_pairwise_similarity":feature_means[field]/pair_count,"pair_values":pair_count,
            "pearson_r_with_separate_content_similarity":rho,"correlation_status":status})
    rows.sort(key=lambda item: (-item["mean_similarity_change_when_omitted"], item["attribute"]))
    return {"status": "computed", "material_count": len(normalized), "pair_count": pair_count,
        "method": "mean_absolute_leave_one_feature_out_similarity_change",
        "correlation_method":"streaming_pearson_correlation_with_separately_computed_text_content_similarity",
        "correlation_status":"computed" if any(item["correlation_status"]=="computed" for item in rows) else "undefined",
        "interpretation": "LOFO is descriptive and not a supervised or causal importance score. Correlation is descriptive association with separately computed text-only content similarity; content itself is excluded, but other fields may derive from the same source text. Pairwise rows are dependent, so no p-values are reported.",
        "fields_used": list(FEATURE_FIELDS),"correlation_features":list(CORRELATION_FEATURES),
        "limitations":["pairwise comparisons are statistically dependent","correlation is not causal",
            "content is excluded from correlation to avoid direct self-reference","other attributes may derive from source text and share measurement dependence",
            "constant or zero-variance fields have undefined correlation"],
        "features": rows,
        "visualization":[{"attribute":item["attribute"],
            "leave_one_out_change":item["mean_similarity_change_when_omitted"],
            "content_similarity_correlation":item["pearson_r_with_separate_content_similarity"]}
            for item in rows]}


def _best_evidence_match(prerequisite: str, candidates: list[tuple[str, str]]) -> tuple[float, str, str] | None:
    target = normalize_text(prerequisite)
    target_tokens = set(target.split())
    if not target_tokens:
        return None
    best = None
    for material_id, evidence in candidates:
        normalized = normalize_text(evidence)
        tokens = set(normalized.split())
        if not tokens:
            continue
        exact = target == normalized or target in normalized or normalized in target
        score = 1.0 if exact else len(target_tokens & tokens) / len(target_tokens | tokens)
        candidate = (score, material_id, evidence)
        if best is None or candidate[0] > best[0]:
            best = candidate
    return best


def build_education_graph(records: Iterable[AnalyticalRecord | dict[str, Any]], *,
                          minimum_similarity: float = 0.8,
                          graph_scope: str = "research") -> dict[str, Any]:
    """Build directed prerequisite evidence; cyclic/ambiguous edges are quarantined."""
    if not 0 <= minimum_similarity <= 1:
        raise ValueError("minimum_similarity must be between 0 and 1")
    if graph_scope not in {"research","recommended"}:
        raise ValueError("graph_scope must be research or recommended")
    material = [item if isinstance(item, AnalyticalRecord) else AnalyticalRecord.model_validate(item)
                for item in records]
    if graph_scope=="recommended":
        material=[item for item in material if item.moderation_status=="approved"]
    material = sorted(material, key=lambda item: item.id)
    ids = {item.id for item in material}
    candidates: list[dict[str, Any]] = [];unmatched=[];ambiguous=[];self_loop_conflicts=[]
    for target in material:
        for prerequisite in target.prerequisites:
            own_match=_best_evidence_match(prerequisite,[(target.id,item) for item in target.learning_outcomes])
            if own_match and own_match[0]>=minimum_similarity:
                self_loop_conflicts.append({"material_id":target.id,"prerequisite":prerequisite,
                    "similarity":round(own_match[0],6),"matched_outcome":own_match[2],
                    "conflict":"self_loop","resolution":"excluded; a material cannot be its own prerequisite"})
                continue
            evidence: list[tuple[str, str]] = []
            for source in material:
                if source.id == target.id:
                    continue
                # A learning outcome is evidence that the earlier lesson teaches
                # something; mere mention in key_concepts is not enough.
                evidence.extend((source.id, item) for item in source.learning_outcomes)
            match = _best_evidence_match(prerequisite, evidence)
            if match and match[0] >= minimum_similarity:
                score, source_id, supported_text = match
                tied=[candidate for candidate in evidence
                    if _best_evidence_match(prerequisite,[candidate]) is not None
                    and _best_evidence_match(prerequisite,[candidate])[0]==score]
                tied_ids=sorted({candidate[0] for candidate in tied})
                if len(tied_ids)>1:
                    ambiguous.append({"material_id":target.id,"prerequisite":prerequisite,
                        "candidate_previous_ids":tied_ids,"reason":"equally strong outcome evidence"})
                    continue
                candidates.append({"previous_id": source_id, "next_id": target.id,
                    "similarity": round(score, 6), "matched_prerequisite": prerequisite,
                    "matched_prior_outcome_or_concept": supported_text,
                    "evidence": {"previous_id": source_id, "next_id": target.id,
                        "kind": "prerequisite_supported_by_prior_learning_outcome",
                        "source_subject":next(item.subject for item in material if item.id==source_id),
                        "target_subject":target.subject,
                        "cross_disciplinary":subject_alias_key(next(item.subject for item in material if item.id==source_id))
                            !=subject_alias_key(target.subject)}})
            else:
                unmatched.append({"material_id":target.id,"prerequisite":prerequisite})
    # Keep one strongest evidence-backed edge for each ordered pair.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for edge in candidates:
        key = edge["previous_id"], edge["next_id"]
        if key not in unique or edge["similarity"] > unique[key]["similarity"]:
            unique[key] = edge
    candidate_edges = sorted(unique.values(), key=lambda item: (item["previous_id"], item["next_id"]))
    # Tarjan SCC: every edge internal to a non-trivial SCC participates in a
    # contradiction/cycle. Preserve those evidence records separately, and do
    # not choose an arbitrary edge to remove from the recommended DAG.
    adjacency={item_id:[] for item_id in ids}
    for edge in candidate_edges:adjacency[edge["previous_id"]].append(edge["next_id"])
    index=0;indices={};low={};stack=[];on_stack=set();components=[]
    def visit(node):
        nonlocal index
        indices[node]=low[node]=index;index+=1;stack.append(node);on_stack.add(node)
        for nxt in adjacency[node]:
            if nxt not in indices:visit(nxt);low[node]=min(low[node],low[nxt])
            elif nxt in on_stack:low[node]=min(low[node],indices[nxt])
        if low[node]==indices[node]:
            component=[]
            while True:
                member=stack.pop();on_stack.remove(member);component.append(member)
                if member==node:break
            if len(component)>1:components.append(set(component))
    for node in sorted(ids):
        if node not in indices:visit(node)
    conflicts=[];edges=[]
    for edge in candidate_edges:
        component=next((group for group in components if edge["previous_id"] in group and edge["next_id"] in group),None)
        if component:
            conflicts.append({**edge,"conflict":"cycle","cycle_component":sorted(component),
                "resolution":"excluded from recommended sequence; evidence retained for review"})
        else:edges.append(edge)
    previous = {item_id: [] for item_id in ids}
    following = {item_id: [] for item_id in ids}
    for edge in edges:
        following[edge["previous_id"]].append(edge["next_id"])
        previous[edge["next_id"]].append(edge["previous_id"])
    return {"schema_version": "education-graph-v2", "status": "computed",
        "graph_scope":graph_scope,
        "method": "explicit_prerequisite_match_to_prior_outcome_or_concept",
        "minimum_similarity": minimum_similarity,
        "recommended_sequence_acyclic":True,
        "nodes": [{"material_id": item.id, "moderation_status":item.moderation_status,
            "previous_ids": sorted(previous[item.id]),"next_ids": sorted(following[item.id]),
            "links_status":"established" if previous[item.id] or following[item.id] else "no_supported_links"}
            for item in material],
        "edges": edges,"conflicts":conflicts,"self_loop_conflicts":self_loop_conflicts,
        "ambiguous_prerequisites":ambiguous,
        "unmatched_prerequisites":unmatched,
        "unmatched_prerequisite_details":[{**item,"reason":"no sufficiently strong learning-outcome evidence"}
            for item in unmatched]}


def apply_graph_links(records: Iterable[AnalyticalRecord], graph: dict[str, Any]) -> list[AnalyticalRecord]:
    """Materialize previous/next lists from the edge list, never as independent inputs."""
    nodes = {item["material_id"]: item for item in graph.get("nodes", [])}
    return [record.model_copy(update={
        "previous_ids": list(nodes.get(record.id, {}).get("previous_ids", [])),
        "next_ids": list(nodes.get(record.id, {}).get("next_ids", [])),
    }) for record in records]
