# Material Analysis demonstrations

This directory is reserved for real `qwen3.5:4b` outputs. No model result is present from the current sandbox run: connection to local Ollama on `127.0.0.1:11434` was denied (`WinError 10013`). We intentionally do not fabricate example model outputs.

The reproducible inputs and separately stored subject/topic expectations are under `tests/fixtures/material_analysis/`. Run the following on the host with Ollama and the model already available; this writes only v0.3.3 demonstration files and preserves the historical multimodal benchmark files:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
.\.venv\Scripts\python.exe scripts\benchmark_material_analysis.py --config configs\local.yaml --enriched-dir tests\fixtures\material_analysis\enriched --expectations tests\fixtures\material_analysis\reference_expectations.json --output docs\demo_material_analysis\benchmark_host_v033.json --budget-seconds 3600
```

The script writes actual structured output per material to `benchmark_host_v033_runs/forced_inference/`, the cache replay to `benchmark_host_v033_runs/cached_replay/`, and aggregate JSON/JSONL/CSV into those pass directories. The report explicitly marks that it is not a model cold-start measurement.
