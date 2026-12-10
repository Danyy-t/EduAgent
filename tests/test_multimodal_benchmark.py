from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.benchmark_multimodal import aggregate, run
from eduagent.multimodal_models import ASRResult, OCRResult, VisionResult
from scripts.validate_asr import reference_metrics


def test_aggregate_reports_each_modality_and_its_cache():
    record=SimpleNamespace(
        processing_status="partial",
        ocr_results=[OCRResult(operation_id="o",material_id="m",source_id="s",artifact_id="i",
            status="success",cache_status="hit")],
        asr_results=[ASRResult(operation_id="a",material_id="m",source_id="s",artifact_id="w",
            status="success",audio_duration_seconds=2,duration_seconds=1,cache_status="miss")],
        vision_results=[VisionResult(operation_id="v",material_id="m",source_id="s",artifact_id="i",
            status="failed",errors=["offline"],cache_status=None),
            VisionResult(operation_id="v2",material_id="m",source_id="s",artifact_id="j",
            status="success",warnings=["ai_cache_miss:cache_not_found"],cache_status="hit")],
        artifact_coverage={"artifacts_total":2,"cache_hits":1,"cache_misses":1,"vision_model_calls":0})
    result=aggregate([record])
    by=result["operations"]["by_modality"]
    assert by["ocr"]=={"operations":1,"statuses":{"success":1},"cache_hits":1,"cache_misses":0}
    assert by["asr"]=={"operations":1,"statuses":{"success":1},"cache_hits":0,"cache_misses":1}
    assert by["vision"]["statuses"]=={"failed":1,"success":1}
    assert result["warnings"]==[]
    assert result["cached_historical_warnings"]==["ai_cache_miss:cache_not_found"]


def test_audio_required_benchmark_rejects_envelopes_without_audio(tmp_path):
    envelopes=tmp_path/"envelopes";envelopes.mkdir()
    with pytest.raises(ValueError,match="No envelope with audio"):
        run(Path("configs/local.yaml"),envelopes,tmp_path/"report.json",require_audio=True)


def test_asr_reference_metrics_are_not_fabricated_for_failed_or_empty_runs(tmp_path):
    audio=tmp_path/"speech.wav";audio.write_bytes(b"not decoded")
    result=reference_metrics("",audio,"unavailable")
    assert result=={"status":"not_measured_asr_not_successful_or_empty","wer":None,"cer":None}


