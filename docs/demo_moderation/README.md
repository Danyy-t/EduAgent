# v0.3.4 moderation evidence

## Historical reports

`benchmark_host.json`, `benchmark_host_v2.json` and `benchmark_host_v3.json` are preserved as supplied/created historical evidence. The user confirmed the v3 run took place with external networking physically disconnected. It evaluated six materials without technical errors, but only 1/6 decisions matched. All six were partial. Replay had 24/24 moderation operation-cache hits and zero current model calls; result-cache hits were zero because no result was complete. See [DEVELOPMENT_STATUS.md](../DEVELOPMENT_STATUS.md) for measurements and fixture review.

v3's `recommendation_only` and `conditional_na` materials were 17 and 15 words against a mandatory minimum of 20, so their expected `approved` labels were incorrect. The old files remain unchanged for traceability.

## Corrected v4 acceptance set

Generate with:

```powershell
.\.venv\Scripts\python.exe scripts\generate_moderation_fixtures.py --output tests\fixtures\moderation_acceptance --version v4
```

Fixtures are written under `tests/fixtures/moderation_acceptance/v4`; expected labels and source-status directives are outside model input. Full cases have at least 32 words except the intentional two-word complete `insufficient` case. `insufficient_partial` uses upstream partial status so its three-word extracted excerpt cannot establish the full source length.

Run the real local benchmark only with preinstalled Ollama/model and external networking disabled. Save to the new `benchmark_host_v4.json`; never overwrite v1–v3. The exact command is in [TEST_PLAN.md](../TEST_PLAN.md). No v4 model output or timing is claimed until that host run is completed.
