# План и результаты тестирования

## Актуальные автоматические проверки

Последний полный локальный запуск на Python 3.12.10 и существующем `.venv`:

- **118 passed, 4 skipped, 0 failed, 7 warnings за 16.41 с** (122 теста всего).
- 4 skip — FFmpeg/FFprobe и встроенное PPTX-видео не обнаружились в sandbox. На текущем host этапе видео не требуется.
- 7 warnings в pytest summary — две Typer/Click deprecation и пять SWIG/PyMuPDF deprecations. После summary Python дополнительно напечатал SWIG `swigvarlink` deprecation.
- `tests/test_moderation.py`: **18 passed, 2 Typer/Click warnings**.
- Syntax compile check для пакета и moderation scripts: выполнен.

В модерации автоматические тесты проверяют strict config, исходные цитаты, provenance, отсутствующую/пустую/повреждённую/неподдерживаемую policy, policy cache hit/invalidation, конфликтующие правила, исключение method document из обычного inventory, decision/score, applicability, partial coverage, кэширование rejected, изменение анализа, invalid/truncated JSON и CLI help. Fake provider используется исключительно в этих unit tests. Это не заменяет обращения к реальной Ollama.

## v0.3.4 Local host acceptance (ещё требуется)

Не найден сохранённый локальный host pytest log текущего этапа. Следующие команды нужно запустить пользователю из PowerShell; перед benchmark физически отключить внешний интернет и проверить, что Ollama локальна, модель уже установлена и `OLLAMA_NO_CLOUD=1`.

```powershell
Set-Location C:\Users\Asus\Downloads\EduAgent
$env:OLLAMA_NO_CLOUD = "1"
$env:HF_HUB_OFFLINE = "1"
.\.venv\Scripts\python.exe scripts\generate_moderation_fixtures.py --output tests\fixtures\moderation_acceptance
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\eduagent.exe moderation policy --config configs\local.yaml --requirements-path tests\fixtures\moderation_acceptance\demo_requirements.md --force
.\.venv\Scripts\eduagent.exe moderate --config configs\local.yaml --analysis-dir docs\demo_material_analysis\benchmark_host_v033_v2_runs\forced_inference --enriched-dir tests\fixtures\material_analysis\enriched --requirements-path tests\fixtures\moderation_acceptance\demo_requirements.md --material-id accept-ml-regression --force --output docs\demo_moderation\cli_host
.\.venv\Scripts\python.exe scripts\benchmark_moderation.py --config configs\local.yaml --requirements tests\fixtures\moderation_acceptance\demo_requirements.md --materials tests\fixtures\moderation_acceptance\materials --limit 4 --budget-seconds 900 --output docs\demo_moderation\benchmark_host_20261211.json --force
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp\host-v034
```

Скрипт делает forced pass, затем отдельный cache replay; результаты сохраняются в заданный новый файл. Он не перезаписывает benchmark v0.3.3. Проверить реальные decision/evaluation/evidence outputs вручную; score не является LLM confidence. Runtime на домашнем компьютере не переносить на конкурсную конфигурацию.

Если недоступна Ollama, запуск не должен переключаться на облако. Зафиксировать ошибку и повторить при доступном заранее установленном локальном model runtime.

## Известные ограничения тестирования

- Реальный host inference/JSON Schema, policy extraction, decision quality, cache replay и offline isolation v0.3.4 ещё не подтверждены.
- Тесты не проверяют семантическую правильность настоящих рекомендаций. Acceptance policy синтетическая и не описывает требования чемпионата.
- Для сканированного PDF OCR использует существующий Tesseract; если он недоступен/низкое качество, policy extraction должна завершиться неполно/ошибкой, не фиктивным approve.
- Проверка цитаты подтверждает буквальное присутствие span, но не логическую достаточность рассуждения модели.

## История

- v0.3.3 accepted benchmark v2: 3 materials, 3 records; success 2/partial 1/failed 0; first 316.391 s, 8 calls, 12,206 tokens, 0/8 hits/misses; replay 0.722 s, 8 hits, no calls. См. [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).
- v0.3.2 host acceptance: 77 passed; local OCR/ASR/Vision and ASR WER/CER recorded in development status.
