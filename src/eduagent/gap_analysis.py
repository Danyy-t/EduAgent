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
    material=[item for item in material if item.moderation_status=="approved"]
    if not material:
        return {"schema_version":"topic-gaps-v2","status":"insufficient_data",
            "approved_material_count":0,"minimum_topic_count":minimum_topic_count,
            "topic_frequencies":[],"proposals":[],
            "conclusion_limits":{"generation_requires_explicit_user_selection":True}}
    graph = build_education_graph(material, minimum_similarity=minimum_similarity,graph_scope="recommended")
    topic_groups: dict[tuple[str,str], list[AnalyticalRecord]] = {}
    for item in material:
        subject_key=normalize_text(item.subject);topic_key=normalize_text(item.topic)
        if topic_key:
            topic_groups.setdefault((subject_key,topic_key), []).append(item)
    topic_counts = Counter({key: len(items) for key, items in topic_groups.items()})
    proposals_by_key:dict[tuple[str,str,str],dict[str,Any]]={}
    for item in material:
        unmatched = [row["prerequisite"] for row in graph["unmatched_prerequisites"]
                     if row["material_id"] == item.id]
        for prerequisite in unmatched:
            key=(normalize_text(item.subject),normalize_text(prerequisite),"missing_prerequisite")
            proposal=proposals_by_key.setdefault(key,{"proposal_id":f"gap:{key[0]}:{key[1]}",
                "subject":item.subject,"suggested_topic":prerequisite,"gap_kind":"uncovered_prerequisite",
                "material_ids":[],"related_material_ids":[],"evidence":[],
                "rationale":"An existing material declares this prerequisite, but the approved corpus contains no sufficiently supported prior learning outcome.",
                "expected_role":"Teach this prerequisite before the linked target material(s).",
                "generation_requires_user_selection":True})
            if item.id not in proposal["material_ids"]:proposal["material_ids"].append(item.id)
            proposal["related_material_ids"].append(item.id)
            proposal["evidence"].append({"material_id":item.id,"field":"prerequisites","value":prerequisite})
    for (subject_key,topic_key), items in sorted(topic_groups.items()):
        count = topic_counts[(subject_key,topic_key)]
        if count < minimum_topic_count:
            group_key=(subject_key,topic_key,"underrepresented_topic")
            proposals_by_key[group_key]={"proposal_id":f"underrepresented:{subject_key}:{topic_key}",
                "subject":items[0].subject,"suggested_topic":items[0].topic,
                "gap_kind":"underrepresented_topic","material_ids":sorted(item.id for item in items),
                "related_material_ids":sorted(item.id for item in items),"observed_count":count,
                "minimum_topic_count":minimum_topic_count,
                "evidence":[{"material_id":item.id,"field":"topic","value":item.topic,
                    "subject":item.subject} for item in items],
                "rationale":"The configured within-discipline coverage threshold is not met. Low frequency alone does not establish a pedagogical need.",
                "expected_role":"Review whether a deeper explanation or practice step is needed in this discipline.",
                "generation_requires_user_selection":True}
    for ambiguous in graph.get("ambiguous_prerequisites",[]):
        target=next((item for item in material if item.id==ambiguous["material_id"]),None)
        if target is None:continue
        key=(normalize_text(target.subject),normalize_text(ambiguous["prerequisite"]),"ambiguous")
        proposals_by_key[key]={"proposal_id":f"ambiguous:{key[0]}:{key[1]}","subject":target.subject,
            "suggested_topic":ambiguous["prerequisite"],"gap_kind":"ambiguous_result",
            "material_ids":[target.id],"related_material_ids":ambiguous["candidate_previous_ids"],
            "evidence":[{"material_id":target.id,"field":"prerequisites","value":ambiguous["prerequisite"]},
                {"candidate_previous_ids":ambiguous["candidate_previous_ids"]}],
            "rationale":"Several existing learning outcomes support this prerequisite equally; evidence does not establish which sequence is appropriate.",
            "expected_role":"Expert review is required before deciding whether a separate learning step is needed.",
            "generation_requires_user_selection":True}
    proposals=sorted(proposals_by_key.values(),key=lambda item:item["proposal_id"])
    for item in proposals:
        item["material_ids"]=sorted(set(item["material_ids"]))
        item["related_material_ids"]=sorted(set(item["related_material_ids"]))
        # Preserve evidence order but remove repeated evidence produced by duplicate prerequisite declarations.
        item["evidence"]=list({str(evidence):evidence for evidence in item["evidence"]}.values())
    return {"schema_version": "topic-gaps-v2", "status": "computed","graph_scope":"recommended",
        "approved_material_count": len(material), "minimum_topic_count": minimum_topic_count,
        "topic_frequencies": [{"subject":items[0].subject,"topic":items[0].topic,
            "normalized_subject":subject_key,"normalized_topic":topic_key,"count":len(items)}
            for (subject_key,topic_key),items in sorted(topic_groups.items())],
        "graph_evidence":{"edges":graph["edges"],"conflicts":graph.get("conflicts",[]),
            "unmatched_prerequisites":graph["unmatched_prerequisites"],
            "ambiguous_prerequisites":graph.get("ambiguous_prerequisites",[])},
        "conclusion_limits":{"low_frequency_is_not_proof_of_curriculum_gap":True,
            "generation_requires_explicit_user_selection":True,
            "missing_transitions_not_proposed_without_sequence_evidence":True,
            "insufficient_information_does_not_create_topic_claims":True},
        "proposal_types_supported":["uncovered_prerequisite","underrepresented_topic","ambiguous_result"],
        "proposals":proposals}
