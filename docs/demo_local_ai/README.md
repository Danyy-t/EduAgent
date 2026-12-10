# Локальные демонстрационные материалы ИИ

- `vision_shapes.png` — синтетическое изображение, программно созданное локально `scripts/create_local_ai_demo.py`.
- `material_envelopes/` — четыре фактических технических envelope из ранее принятого extraction prepare.
- `history/benchmark_host_acceptance_2026-12-10.json` — неизменённая фактическая запись host benchmark прежней версии (SHA-256 зафиксирован в `docs/DEVELOPMENT_STATUS.md`). В ней есть Vision успех и содержательно неверная, хотя schema-valid карточка.
- `benchmark.json` — исходный файл пользователя, сохранён без перезаписи.
- `benchmark_codex_environment.json` — только ошибка sandbox при попытке подключения; в нём нет результата модели.
- `benchmark_v2.json` или `benchmark_latest.json` следует создавать новым реальным host запуском. Если Ollama недоступна, benchmark явно запишет preflight unavailable.

Текущий benchmark использует только синтетические тексты из `tests/fixtures/ai_quality_cases.json` и локальное тестовое изображение. Он отделяет структурную схему от предметных checks. Не интерпретировать `status=success` JSON parsing как доказательство содержательной правильности.

```powershell
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\create_local_ai_demo.py
.\.venv\Scripts\python.exe scripts\benchmark_ollama.py --config configs\local.yaml --output docs\demo_local_ai\benchmark_v2.json --max-seconds 900 --force
```
