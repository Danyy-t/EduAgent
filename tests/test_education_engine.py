from eduagent.analysis import AnalyticalRecord
from eduagent.education import (analyze_feature_importance, apply_graph_links,
    build_education_graph, compare_subject_labels)
from eduagent.gap_analysis import propose_topic_gaps
from eduagent.generation import GeneratedLessonDraft, generate_and_moderate
from eduagent.config import EduAgentConfig
from eduagent.providers.base import ProviderError
import pytest


def record(material_id, *, subject, topic, concepts=(), prerequisites=(), outcomes=(), content=""):
    return AnalyticalRecord(id=material_id, subject=subject, topic=topic, content=content,
        annotation=f"Учебный материал о теме {topic} с ключевыми понятиями.",
        lesson_type="theory", key_concepts=list(concepts), prerequisites=list(prerequisites),
        learning_outcomes=list(outcomes), difficulty="intermediate", moderation_status="approved",
        moderation_score=100)


def test_feature_importance_is_dataset_level_and_handles_small_dataset():
    first = record("a", subject="Физика", topic="Движение", concepts=["скорость"], content="тело движется")
    second = record("b", subject="Физика", topic="Ускорение", concepts=["ускорение"], content="скорость меняется")
    result = analyze_feature_importance([first, second])
    assert result["status"] == "computed"
    assert result["material_count"] == 2 and result["pair_count"] == 1
    assert {item["attribute"] for item in result["features"]} >= {"subject", "topic", "content"}
    assert all(0 <= item["mean_similarity_change_when_omitted"] <= 1 for item in result["features"])
    assert "not a supervised or causal" in result["interpretation"]
    assert result["correlation_method"]=="streaming_pearson_correlation_with_separately_computed_text_content_similarity"
    assert "content" not in result["correlation_features"]
    assert "moderation_status" not in result["fields_used"]
    single = analyze_feature_importance([first])
    assert single["status"] == "insufficient_material_pairs" and single["features"] == []


def test_graph_edges_are_directed_and_require_matching_prerequisite_evidence():
    previous = record("prev", subject="Физика", topic="Скорость", concepts=["скорость"],
        outcomes=["Определять скорость движения"])
    next_item = record("next", subject="Физика", topic="Ускорение", concepts=["ускорение"],
        prerequisites=["Определять скорость движения"])
    unrelated = record("bio", subject="Биология", topic="Клетка", concepts=["органеллы"],
        prerequisites=["Знать строение клетки"])
    graph = build_education_graph([next_item, unrelated, previous])
    assert [(edge["previous_id"], edge["next_id"]) for edge in graph["edges"]] == [("prev", "next")]
    assert graph["unmatched_prerequisites"] == [{"material_id": "bio", "prerequisite": "Знать строение клетки"}]
    linked = {item.id: item for item in apply_graph_links([previous, next_item, unrelated], graph)}
    assert linked["prev"].next_ids == ["next"]
    assert linked["next"].previous_ids == ["prev"]
    assert linked["bio"].previous_ids == linked["bio"].next_ids == []


def test_gap_analysis_only_proposes_evidenced_prerequisite_gaps_and_user_selects():
    item = record("math-1", subject="Математика", topic="Производная",
        prerequisites=["Знать предел функции"], outcomes=["Находить производную функции"])
    result = propose_topic_gaps([item], minimum_topic_count=2)
    assert len(result["proposals"]) == 2
    assert {item["gap_kind"] for item in result["proposals"]} == {
        "uncovered_prerequisite", "underrepresented_topic"}
    assert all(item["generation_requires_user_selection"] for item in result["proposals"])
    assert result["proposals"][0]["evidence"]
    assert all("expected_role" in proposal and "related_material_ids" in proposal for proposal in result["proposals"])


def test_subject_alias_matching_handles_languages_and_does_not_merge_unrelated_fields():
    assert compare_subject_labels("Машинное обучение", "Machine learning")["canonical_match"]
    assert compare_subject_labels("Физика", "Physics")["canonical_match"]
    assert not compare_subject_labels("Физика", "Биология")["canonical_match"]
    # Data Science is related to ML but is not treated as an exact alias/synonym.
    assert not compare_subject_labels("Data Science", "Машинное обучение")["canonical_match"]


def test_generated_draft_is_strict_and_generation_refuses_cloud_or_offline_mode():
    text = "Достаточно длинный учебный текст для проверки валидации сгенерированного кандидата. " * 3
    draft = GeneratedLessonDraft(title="Основы регрессии", content=text,
        key_concepts=["модель", "прогноз"], learning_outcomes=["строить прогноз"])
    assert len(draft.content) >= 150
    with pytest.raises(Exception):
        GeneratedLessonDraft.model_validate({**draft.model_dump(), "extra": "not allowed"})

    config = EduAgentConfig.model_validate({"ai": {"provider": "openai", "mode": "offline"}})
    with pytest.raises(ProviderError, match="strict local Ollama"):
        generate_and_moderate(config=config, repository=object(), policy=object(), topic="Регрессия")


def test_generation_request_identity_is_idempotent_without_semantic_merging():
    from eduagent.generation.workflow import _stable_request_id
    assert _stable_request_id("Линейная регрессия",None,None)==_stable_request_id("линейная   регрессия",None,None)
    assert _stable_request_id("Линейная регрессия",None,None)!=_stable_request_id("Логистическая регрессия",None,None)
    assert _stable_request_id("Линейная регрессия","Математика",None)!=_stable_request_id("Линейная регрессия","Физика",None)


def test_graph_quarantines_cycles_and_builds_approved_only_view():
    a=record("a",subject="Математика",topic="A",outcomes=["Владеть понятием B"],prerequisites=["Владеть понятием A"])
    b=record("b",subject="Математика",topic="B",outcomes=["Владеть понятием A"],prerequisites=["Владеть понятием B"])
    rejected=record("r",subject="Физика",topic="B",outcomes=["Владеть понятием C"])
    rejected=rejected.model_copy(update={"moderation_status":"rejected"})
    research=build_education_graph([a,b,rejected])
    assert research["edges"]==[] and len(research["conflicts"])==2
    assert research["recommended_sequence_acyclic"] is True
    recommended=build_education_graph([a,b,rejected],graph_scope="recommended")
    assert {node["material_id"] for node in recommended["nodes"]}=={"a","b"}


def test_research_graph_retains_moderation_status_for_nonapproved_materials():
    approved=record("approved",subject="Math",topic="Functions",outcomes=["Solve linear equations"])
    rejected=record("rejected",subject="Math",topic="Equations",prerequisites=["Solve linear equations"])
    rejected=rejected.model_copy(update={"moderation_status":"rejected"})
    research=build_education_graph([approved,rejected],graph_scope="research")
    assert {node["material_id"]:node["moderation_status"] for node in research["nodes"]}=={
        "approved":"approved","rejected":"rejected"}
    assert [(edge["previous_id"],edge["next_id"]) for edge in research["edges"]]==[("approved","rejected")]
    recommended=build_education_graph([approved,rejected],graph_scope="recommended")
    assert {node["material_id"] for node in recommended["nodes"]}=={"approved"}


def test_equal_outcome_evidence_is_ambiguous_and_not_randomly_linked():
    first=record("first",subject="Физика",topic="Статика",outcomes=["Определять равновесие системы"])
    second=record("second",subject="Физика",topic="Механика",outcomes=["Определять равновесие системы"])
    target=record("target",subject="Инженерия",topic="Расчёт",prerequisites=["Определять равновесие системы"])
    graph=build_education_graph([first,second,target])
    assert graph["edges"]==[]
    assert graph["ambiguous_prerequisites"][0]["candidate_previous_ids"]==["first","second"]


def test_graph_reports_self_prerequisite_conflict():
    item=record("self",subject="Math",topic="Linear functions",
        outcomes=["Solve linear equations"],prerequisites=["Solve linear equations"])
    graph=build_education_graph([item])
    assert graph["edges"]==[]
    assert graph["self_loop_conflicts"][0]["conflict"]=="self_loop"


def test_gap_topic_frequency_is_separated_by_subject():
    first=record("math",subject="Математика",topic="Векторы")
    second=record("physics",subject="Физика",topic="Векторы")
    result=propose_topic_gaps([first,second],minimum_topic_count=2)
    assert {(item["normalized_subject"],item["normalized_topic"]) for item in result["topic_frequencies"]}=={
        ("математика","векторы"),("физика","векторы")}
    assert len([item for item in result["proposals"] if item["gap_kind"]=="underrepresented_topic"])==2
