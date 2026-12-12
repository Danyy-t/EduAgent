# EduAgent Full Host Acceptance

Обновлено: 2026-12-12.

## Назначение и ограничения

Runner создаёт отдельный run-каталог с уникальным ID, атомарно сохраняет состояние стадий и позволяет продолжать работу. Каждый subprocess получает собственный stdout/stderr log. Продукционный `EDUAGENT_STORAGE_DSN` никогда не передаётся дочерним процессам приёмки. PostgreSQL запускается только по явному opt-in и только на отдельной тестовой БД `eduagent_test` с loopback-адресом и ограниченной ролью, проверяемыми существующими guards.

Suite не устанавливает программы/модели, не загружает модели, не вызывает облачные API, не создаёт и не очищает PostgreSQL-схемы. `OLLAMA_NO_CLOUD=1`, а конфигурация acceptance использует только локальный Ollama без fallback. Продукционный pipeline и конкурсная база не используются.

Run-каталоги находятся в `results/host_acceptance/<run_id>/`. Успешные стадии пропускаются при resume; ошибки можно повторить флагом `-RetryFailed`. Входные данные и история предыдущих запусков не перезаписываются.

## Команды Windows PowerShell

Сначала задайте уже установленные инструменты (пути не записываются в исходники):

```powershell
$env:EDUAGENT_FFMPEG = (Get-Command ffmpeg).Source
$env:EDUAGENT_FFPROBE = (Get-Command ffprobe).Source
$env:EDUAGENT_TESSERACT = (Get-Command tesseract).Source
$env:EDUAGENT_ASR_MODEL_PATH = (Resolve-Path .\models\faster-whisper-base).Path
$env:OLLAMA_NO_CLOUD = '1'
```

Если инструмент отсутствует в `PATH`, задайте соответствующую переменную полным путём к уже установленному executable. Не запускайте `uv sync`, установщики или скачивание модели для этого сценария.

Полная автоматизированная приёмка доступных этапов с реальным локальным AI и PostgreSQL:

```powershell
& .\scripts\run_host_acceptance.ps1 -Group all -RunId host_20261212_01 -ConfirmRealAI -ConfirmPostgres
```

Полная команда требует заранее подготовленных отдельных пустых совместимых схем для PostgreSQL host tests, incremental source и snapshot destination. Используются переменные:

```text
EDUAGENT_TEST_POSTGRES_DSN
EDUAGENT_TEST_POSTGRES_SCHEMA
EDUAGENT_INCREMENTAL_TEST_DSN
EDUAGENT_INCREMENTAL_TEST_SCHEMA
EDUAGENT_INCREMENTAL_DEST_SCHEMA
EDUAGENT_ALLOW_INCREMENTAL_PG=YES   # runner выставляет только дочернему incremental процессу
```

Если локальная политика не позволяет запустить `.ps1`, не меняйте глобальную Execution Policy. Можно запустить helper процессно так: `powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\scripts\run_host_acceptance.ps1 ...`.

Обе переменные DSN должны указывать на выделенную `eduagent_test`, loopback PostgreSQL и логин `eduagent_participant`; схемы должны быть различны и заранее подготовлены/проверены штатным helper. Runner ничего не создаёт и не удаляет. Не экспортируйте `EDUAGENT_STORAGE_DSN` для этой задачи.

Без БД и реального inference сначала можно проверить fixtures и Extraction:

```powershell
& .\scripts\run_host_acceptance.ps1 -Group preflight -RunId host_20261212_local
& .\scripts\run_host_acceptance.ps1 -Group fixtures -RunId host_20261212_local
& .\scripts\run_host_acceptance.ps1 -Group extraction -RunId host_20261212_local
& .\scripts\run_host_acceptance.ps1 -Group regression -RunId host_20261212_local
```

Доступные группы: `preflight`, `fixtures`, `extraction`, `multimodal`, `analysis`, `moderation`, `postgres`, `regression`, `all`. `multimodal`, `analysis` и `moderation` требуют `-ConfirmRealAI`; PostgreSQL требует `-ConfirmPostgres`.

Возобновление после прерывания:

```powershell
& .\scripts\run_host_acceptance.ps1 -Group all -Resume host_20261212_01 -RetryFailed -ConfirmRealAI -ConfirmPostgres
```

Без `-RetryFailed` ранее завершившиеся FAIL/BLOCKED-стадии остаются как есть; завершённые PASS не повторяются. Если сменился fixture/config, создайте новый RunId, а не продолжайте старый.

## Стадии

| Группа | Реальные действия | Артефакты |
|---|---|---|
| preflight | Python/.venv, модули, executable `--version`, OCR-языки, ASR-файлы, `uv lock --check --offline`, `uv pip check`, `compileall`, strict config validation; live Ollama doctor только с opt-in | `environment.json`, логи |
| fixtures | Генерация независимого набора из локальных библиотек; копирование настоящей русской речи; FFmpeg mux с этим WAV; отдельный эталон вне source tree | `dataset_manifest.json`, `expected_results.json`, `methodology.md`, `acceptance_config.yaml` |
| extraction | `inventory → extract → group → prepare`, затем реальный повтор Extraction; проверка результатов и cache hit/miss | `pipeline/*`, `extraction_benchmark.json`, `extraction_first.json`, `extraction_repeat.json` |
| multimodal | Реальный `enrich`, OCR/ASR/Vision benchmark с WER/CER, cache replay; локальный Ollama text/schema/vision/cache/truncation benchmark | enriched JSON, `multimodal_benchmark.json`, `ollama_benchmark.json` |
| analysis | CLI-анализ датасета и benchmark subject/topic/evidence/status/cache | `analysis/`, `analysis_benchmark.json`, `analysis_expectations.json` |
| moderation | Реальная модерация независимого набора по тестовой политике и повтор v4 acceptance cases | `moderation/`, `moderation_benchmark.json` |
| postgres | Существующие host PG tests и S01–S15 incremental runner с отдельными схемами/guard | `postgres.junit.xml`, runner report |
| regression | Полный pytest без автоматического подключения к тестовой БД | `pytest.junit.xml`, `pytest.log`-эквивалент stdout/stderr, `pytest_summary.json` |

Runner создаёт `ACCEPTANCE_REPORT.md`, `ACCEPTANCE_REPORT.html`, `acceptance_summary.json` и `state.json`. Секреты и DSN в отчёты не записываются.

## Контрольный набор

`generate_host_acceptance_dataset.py` формирует 29 отдельных папок материалов и 62 физических файла в проверенном запуске. Набор включает Markdown/TXT, CSV, DOCX, PPTX с заметками/изображениями/таблицей/встроенным видео, XLSX с несколькими листами/формулой/комментарием/картинкой, двухстраничные PDF, скан-only PDF, PNG/JPEG изображения с английской подписью, реальный WAV и видео с его аудиодорожкой, вложенные ZIP, prompt-injection текст, короткий материал, материал с числом без единицы, повреждённый PDF, неизвестное расширение, длинный текст, одинаковые байты в разных логических папках и заранее перечисленные отсутствующие темы.

`expected_results.json` расположен рядом с run-каталогом, за пределами `dataset/`, не включён в extraction config source, и не передаётся агентам/LLM. Эталонные moderation labels — лабораторный синтетический набор, не конкурсные решения. Ошибки эталона исправляются с обоснованием, а не подгоняются к ответам модели.

## Фактический результат sandbox на 2026-12-12

Артефакты: `results/host_acceptance/20261212_host_acceptance_delivery/`.

- Preflight: PASS; Python 3.12.10, документные библиотеки, Faster Whisper/PyAV/SQLAlchemy/psycopg доступны; FFmpeg и FFprobe 9.1 выполняются; Tesseract 5.4 и `eng/rus/osd` обнаружены; локальная Whisper Base модель найдена; offline lock check и dependency check прошли.
- Fixtures: PASS; 29 логических материалов, 62 файла; FFmpeg реально создал MP4 с H.264 и AAC, исходная WAV контрольная сумма сохранена.
- Extraction: PASS; 62 корневых файла, 29 MaterialEnvelope, 80 узлов рекурсивных результатов; 60 success, 1 partial (неподдержанный embedded object), 1 failed (намеренно повреждённый PDF); 48 ссылок на media artifacts, отсутствующих артефактов — 0; 16 таблиц. Cache: первый проход 56 miss/5 hit (дубли содержимого), повторный 60 hit/2 miss; все успешные материалы попали в cache hit, failed результат не был принят как hit.
- Полный pytest: **221 passed, 7 skipped, 0 failed, 7 warnings** из 228 тестов. Все 7 skip относятся к реальному PostgreSQL/opt-in, потому что тестовый DSN отсутствовал. FFmpeg/video тесты не пропускались.
- Реальная Ollama проверка была предпринята с `--connect --test-request`, но запрос к `127.0.0.1:11434/api/version` остановлен sandbox (`WinError 10013`); модель не вызвана. OCR/ASR quality inference не запускался. Наличие библиотек и модели не считается доказательством inference; повторите host проверку с `-ConfirmRealAI`.
- PostgreSQL, incremental S01–S15 и полный DB-backed sync/E2E не запускались; тестовый DSN отсутствует. Производственная БД не подключалась.

## Реализация, покрытие и незакрытые блоки

Этот harness обеспечивает воспроизводимый запуск существующих проверок, но **не является завершённой quality oracle для каждого критерия**. Автоматизированный live end-to-end сценарий полного цикла `PostgreSQL sync → feature analysis → education graph/gaps → explicit simulated selection → real generation → moderation → refreshed graph/export` пока не реализован. Fingerprint matrix, feature synthetic ground-truth, graph precision/recall, gap precision/recall и полный D8–D30 grading report остаются `NOT_IMPLEMENTED`/`REVIEW_REQUIRED`, пока не появятся отдельные проверяемые сценарии. D21–D23 и конкурсный D29/D30 нельзя считать покрытыми из-за README или тестового отчёта.

Suite не меняет лимит времени обработки: 120 минут отменены. Время операций измеряется только диагностически. Структурный валидатор и тестовые assertions не доказывают качество модели или конкурсный балл.
