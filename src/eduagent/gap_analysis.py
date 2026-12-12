"""Evidence-backed proposals for missing or underrepresented study topics."""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from .analysis import AnalyticalRecord
from .education import build_education_graph, normalize_text


def propose_topic_gaps(records: Iterable[AnalyticalRecord | dict[str, Any]], *,
                       minimum_topic_count: int = 1, minimum_similarity: float = 0.8) -> dict[str, Any]:
    if minimum_topic_count < 1:
        raise ValueError("minimum_topic_count must be >= 1")
    material = [item if isinstance(item, AnalyticalRecord) else AnalyticalRecord.model_validate(item)
                for item in records]
    graph = build_education_graph(material, minimum_similarity=minimum_similarity)
    topic_groups: dict[str, list[AnalyticalRecord]] = {}
    for item in material:
        key = normalize_text(item.topic)
        if key:
            topic_groups.setdefault(key, []).append(item)
    topic_counts = Counter({key: len(items) for key, items in topic_groups.items()})
    proposals = []
    for item in material:
        unmatched = [row["prerequisite"] for row in graph["unmatched_prerequisites"]
                     if row["material_id"] == item.id]
        for prerequisite in unmatched:
            proposals.append({"proposal_id": f"gap:{item.id}:{normalize_text(prerequisite)}",
                "subject": item.subject, "suggested_topic": prerequisite,
                "gap_kind": "uncovered_prerequisite", "material_ids": [item.id],
                "evidence": [{"material_id": item.id, "field": "prerequisites", "value": prerequisite}],
                "rationale": "An approved material states this prerequisite, but no approved record has a matching prior learning outcome or key concept.",
                "generation_requires_user_selection": True})
    for key, items in sorted(topic_groups.items()):
        count = topic_counts[key]
        if count < minimum_topic_count:
            proposals.append({"proposal_id": f"underrepresented:{key}",
                "subject": items[0].subject, "suggested_topic": items[0].topic,
                "gap_kind": "underrepresented_topic", "material_ids": sorted(item.id for item in items),
                "observed_count": count, "minimum_topic_count": minimum_topic_count,
                "evidence": [{"material_id": item.id, "field": "topic", "value": item.topic}
                             for item in items],
                "rationale": "The configured coverage threshold is not met; this is a dataset-coverage signal, not a curriculum fact.",
                "generation_requires_user_selection": True})
    return {"schema_version": "topic-gaps-v1", "status": "computed",
        "approved_material_count": len(material), "minimum_topic_count": minimum_topic_count,
        "topic_frequencies": [{"topic": items[0].topic, "normalized_topic": key, "count": len(items)}
            for key, items in sorted(topic_groups.items())], "proposals": proposals}
