# План тестирования и текущие результаты

## Автоматические тесты

Последний запуск в текущем рабочем окружении использовал Python 3.12.10 из `.venv` и заданные пользователем пути FFmpeg/FFprobe:

```powershell
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\python.exe -m pytest -v --basetemp .pytest-tmp
```

Результат последнего полного прогона: **61 passed, 0 failed, 0 skipped, 5 SWIG/PyMuPDF deprecation warnings за 5.08 с**. `compileall` и CLI строгая валидация `configs/local.yaml` прошли. Перед успешными полными прогонами был один разовый сбой проверки вложенного PPTX-видео; изолированный повтор и последующие полные прогоны прошли.

## Локальные unit/mock проверки

- Строгая загрузка `configs/local.yaml`, local-only настройки, блокировка cloud/remote endpoints/fallback.
- Ollama `version/tags/show/chat`, model capability, JSON Schema payload, `think=false`, `stream=false`, redirect refusal, отсутствующая модель/сервис.
- Структурный Pydantic response validation, токен-усечение, bounded retry, model digest cache invalidation и bypass при отсутствующем локальном digest.
- AI cache hit без повторного HTTP chat; provenance rebinding; force fresh calls; семантически не прошедший результат не становится usable cache hit; semantic cache требует версии validator.
- Vision payload preparation, SHA validation, artifact/source provenance и failures как типизированный результат.
- Полная регрессия extraction, документов, архивов, группировки и FFmpeg media.

Mock HTTP tests проверяют контракт адаптера, но не поведение Qwen.

## Предыдущая реальная host-проверка

Пользователь подтвердил реальную Ollama 0.40.21 / Qwen3.5:4b интеграцию на предыдущей версии кода и host pytest **56 passed, 0 failed, 0 skipped, 5 warnings за 5.36 с**. Исторический benchmark сохранён в `docs/demo_local_ai/history/benchmark_host_acceptance_2026-12-10.json`. Он показал реальный Vision успех и JSON, валидный структурно, но ошибочный по смыслу. Новый benchmark v2 и semantic cache guard требуют отдельного host прогона.

## Новый реальный benchmark v2

Запуск в этом sandbox завершился до вызова модели: соединение loopback отклонено Windows `WinError 10013`. Диагностика — `docs/demo_local_ai/benchmark_codex_environment.json`; это не модельный результат. Пользовательский реальный прогон:

```powershell
$env:OLLAMA_NO_CLOUD = "1"
.\.venv\Scripts\eduagent.exe config validate --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml
.\.venv\Scripts\eduagent.exe ai doctor --config configs\local.yaml --test-request
.\.venv\Scripts\python.exe scripts\create_local_ai_demo.py
.\.venv\Scripts\python.exe scripts\benchmark_ollama.py --config configs\local.yaml --output docs\demo_local_ai\benchmark_v2.json --max-seconds 900 --force
```

Проверить для трёх синтетических дисциплин раздельные `structural_status`, `semantic_quality_status`, subject/topic checks и исходные `raw_response`; для Vision — оба булевых визуальных результата. Провал quality check обязан остаться видимым и не кэшироваться. Подтвердить cache hit только для результата, который прошёл качество; повторный вызов должен иметь `model_call_count=0` и `usage_is_historical=true`. Output-limit сценарий фиксирует фактический `done_reason` и не выводит бессмысленную скорость при одном токене/микросекундном duration.

## Отдельная offline-приёмка

`OLLAMA_NO_CLOUD=1`, loopback URL, запрет redirects и proxy ограничивают Ollama-клиент, но сами по себе не подтверждают полную работу без внешней сети. Повторить doctor, синтетические benchmark и тесты после отключения внешней сети. Не использовать реальные учебные материалы для benchmark.
