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
    "moderation_status", "moderation_score", "is_generated",
)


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
    pairs = [(left, right) for index, left in enumerate(normalized) for right in normalized[index + 1:]]
    if not pairs:
        return {"status": "insufficient_material_pairs", "material_count": len(normalized),
            "pair_count": 0, "method": "mean_absolute_leave_one_feature_out_similarity_change",
            "features": []}
    per_feature: dict[str, list[float]] = {field: [] for field in FEATURE_FIELDS}
    for left, right in pairs:
        similarities = {field: _similarity(getattr(left, field), getattr(right, field))
                        for field in FEATURE_FIELDS}
        baseline = sum(similarities.values()) / len(FEATURE_FIELDS)
        for field in FEATURE_FIELDS:
            remaining = [value for name, value in similarities.items() if name != field]
            without = sum(remaining) / len(remaining)
            per_feature[field].append(abs(baseline - without))
    rows = [{"attribute": field, "mean_similarity_change_when_omitted": sum(scores) / len(scores),
        "mean_pairwise_similarity": sum(_similarity(getattr(left, field), getattr(right, field))
            for left, right in pairs) / len(pairs),
        "pair_values": len(scores)} for field, scores in per_feature.items()]
    rows.sort(key=lambda item: (-item["mean_similarity_change_when_omitted"], item["attribute"]))
    return {"status": "computed", "material_count": len(normalized), "pair_count": len(pairs),
        "method": "mean_absolute_leave_one_feature_out_similarity_change",
        "interpretation": "Descriptive unsupervised influence on this dataset's equal-weight similarity only; not a supervised or causal importance score.",
        "fields_used": list(FEATURE_FIELDS), "features": rows}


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
                          minimum_similarity: float = 0.8) -> dict[str, Any]:
    """Infer only directed edges supported by an earlier record's outcomes/concepts."""
    if not 0 <= minimum_similarity <= 1:
        raise ValueError("minimum_similarity must be between 0 and 1")
    material = [item if isinstance(item, AnalyticalRecord) else AnalyticalRecord.model_validate(item)
                for item in records]
    material = sorted(material, key=lambda item: item.id)
    ids = {item.id for item in material}
    candidates: list[dict[str, Any]] = []
    for target in material:
        for prerequisite in target.prerequisites:
            evidence: list[tuple[str, str]] = []
            for source in material:
                if source.id == target.id:
                    continue
                evidence.extend((source.id, item) for item in source.learning_outcomes)
                evidence.extend((source.id, item) for item in source.key_concepts)
            match = _best_evidence_match(prerequisite, evidence)
            if match and match[0] >= minimum_similarity:
                score, source_id, supported_text = match
                candidates.append({"previous_id": source_id, "next_id": target.id,
                    "similarity": round(score, 6), "matched_prerequisite": prerequisite,
                    "matched_prior_outcome_or_concept": supported_text,
                    "evidence": {"previous_id": source_id, "next_id": target.id,
                        "kind": "prerequisite_supported_by_prior_learning_outcome_or_concept"}})
    # Keep one strongest evidence-backed edge for each ordered pair.
    unique: dict[tuple[str, str], dict[str, Any]] = {}
    for edge in candidates:
        key = edge["previous_id"], edge["next_id"]
        if key not in unique or edge["similarity"] > unique[key]["similarity"]:
            unique[key] = edge
    edges = sorted(unique.values(), key=lambda item: (item["previous_id"], item["next_id"]))
    previous = {item_id: [] for item_id in ids}
    following = {item_id: [] for item_id in ids}
    for edge in edges:
        following[edge["previous_id"]].append(edge["next_id"])
        previous[edge["next_id"]].append(edge["previous_id"])
    return {"schema_version": "education-graph-v1", "status": "computed",
        "method": "explicit_prerequisite_match_to_prior_outcome_or_concept",
        "minimum_similarity": minimum_similarity,
        "nodes": [{"material_id": item.id, "previous_ids": sorted(previous[item.id]),
            "next_ids": sorted(following[item.id])} for item in material],
        "edges": edges, "unmatched_prerequisites": [
            {"material_id": item.id, "prerequisite": requirement}
            for item in material for requirement in item.prerequisites
            if not any(edge["next_id"] == item.id and edge["matched_prerequisite"] == requirement
                       for edge in edges)]}


def apply_graph_links(records: Iterable[AnalyticalRecord], graph: dict[str, Any]) -> list[AnalyticalRecord]:
    """Materialize previous/next lists from the edge list, never as independent inputs."""
    nodes = {item["material_id"]: item for item in graph.get("nodes", [])}
    return [record.model_copy(update={
        "previous_ids": list(nodes.get(record.id, {}).get("previous_ids", [])),
        "next_ids": list(nodes.get(record.id, {}).get("next_ids", [])),
    }) for record in records]
