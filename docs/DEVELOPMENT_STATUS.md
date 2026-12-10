# EduAgent — состояние разработки

Обновлено: 2026-12-11. **v0.3.1 принят. v0.3.2 ожидает повторной host-приёмки ASR после установки совместимой PyAV. v0.3.3 не начат.**

## Текущее состояние v0.3.2

- OCR, Vision и их cache подтверждены пользователем в офлайн-проверке.
- Подготовлена запись `data/host_acceptance/known_russian_speech.wav`: PCM S16, mono, 16 kHz, 19.27 с, 616,782 байта. Она локальная, не включается в Git.
- Причина обоих ASR failures установлена: Faster Whisper 1.2.1 вызывает `av.open(..., metadata_errors=...)`, а установленный PyAV 19.0.2 больше не принимает этот параметр. Это совпадает с [issue #1589 Faster Whisper](https://github.com/SYSTRAN/faster-whisper/issues/1589); описанный там workaround — `av < 19`.
- В `pyproject.toml` для extra `asr` задано `av>=11,<19`; `uv.lock` обновлён до PyAV 18.1.1 для поддерживаемого Python, сохраняя остальные разрешённые версии. `uv lock --check --offline` успешно проверил lock: 58 пакетов.
- ASR doctor теперь отвергает несовместимую версию PyAV до запуска модели и сообщает версию PyAV, Faster Whisper и причину. Версия PyAV включена в ключ ASR cache.
- Добавлен `scripts/validate_asr.py`: режим `decode` проверяет реальный путь декодирования Faster Whisper без загрузки модели; режим `transcribe` сохраняет реальные сегменты/таймкоды, транскрипцию, длительность, время, RTF, provenance, ошибки и WER/CER при совпадении аудио с эталоном.
- Benchmark теперь отделяет сохранённые в cache предупреждения `ai_cache_miss:*` от предупреждений текущего вызова: они попадают в `cached_historical_warnings`, не выдаются за новую ошибку или новый miss.

## Последние проверки в рабочей среде

- Полный pytest после изменений: **73 passed, 0 failed, 4 skipped, 5 SWIG/PyMuPDF warnings за 9.93 с**. Три media-теста и тест PPTX-видео пропущены, поскольку FFmpeg недоступен в sandbox. Все 75 прежних проверок сохранены; добавлены проверки совместимости PyAV и отсутствия фиктивных WER/CER при неуспешном ASR.
- Регрессионные тесты проверяют, что `av 19.0.2` даёт статус `incompatible_dependency`, совместимая версия допускается, а смена PyAV инвалидирует ASR cache.
- Проверка реального `configs/local.yaml` через ASR doctor сообщает: Faster Whisper 1.2.1 и локальная модель обнаружены, но ASR unavailable из-за PyAV 19.0.2. Реальный smoke вызов записан в [asr_decode_current.json](demo_multimodal/asr_decode_current.json); декодирование не запускалось поверх несовместимой библиотеки.
- `uv sync --offline` не смог установить `av==18.1.1`: нужного Windows wheel нет в локальном uv cache, а сеть sandbox заблокирована. Python, модель Whisper и другие зависимости не переустанавливались; в `.venv` по-прежнему установлен PyAV 19.0.2.

## Зафиксированный host benchmark v1

Не перезаписывать [benchmark_host.json](demo_multimodal/benchmark_host.json) и каталог [benchmark_host_runs](demo_multimodal/benchmark_host_runs): это исторический фактический результат пользователя.

| Показатель | Первый проход | Повторный проход |
|---|---:|---:|
| Время | 293.13655 с | 3.81565 с |
| Материалы / статус | 11; 9 success, 2 partial, 0 failed | 11; 9 success, 2 partial, 0 failed |
| OCR | 15 success | 15 cache hits |
| Vision | 15 success; 10 вызовов модели | 15 cache hits; 0 вызовов модели |
| ASR | 2 failed | 2 failed |
| Cache hits / misses | 10 / 20 | 30 / 0 |
| WER / CER / RTF | не измерены | не измерены |

Пользователь подтвердил, что оба запуска выполнялись без внешнего интернета. Повторный проход ускорился в 76.82 раза. Причина ASR failures — несовместимый PyAV, а не аудиозапись. Предупреждения cache miss из старых vision-результатов сохраняются как история; обновлённый benchmark классифицирует их отдельно.

## Следующий шаг приёмки

1. До отключения сети установить lock-зависимость и получить локальный wheel PyAV 18.1.1 (`uv sync --extra documents --extra local-ai --extra asr --extra test`). После этого отключить интернет.
2. Офлайн проверить версии и выполнить `scripts/validate_asr.py --mode decode`, затем `--mode transcribe` для WAV. Убедиться, что есть русская транскрипция, таймкоды, длительность, processing time, RTF и provenance.
3. Перегенерировать мультимодальные fixtures из этой WAV и выполнить inventory → extract → group → prepare.
4. Запустить benchmark в новый файл [benchmark_host_v2.json](demo_multimodal/benchmark_host_v2.json). Проверить ASR для WAV и embedded-video audio, WER/CER по эталону, ASR cache hit на повторе и отсутствие повторных Vision model calls.
5. Сохранить реальные выходы и выполнить полный pytest на host. Не заявлять нулевой WER; не переходить к v0.3.3 до приёмки.

Точные команды находятся в [README.md](../README.md). Live ASR, host cache повтор и обновлённый интеграционный benchmark пока не выполнены в данной среде.

## Состояние этапов

- v0.3.1 Local AI Integration — принят пользователем.
- v0.3.2 Multimodal Understanding — OCR/Vision host-run подтверждён; ASR ждёт установки совместимого PyAV и повторного offline-run.
- v0.3.3 и далее — не начаты.

## История

- v0.2.7 Extraction Stabilization — принят пользователем: 40 тестов, mixed_dataset и рекурсивный cache.
- v0.2.3 Audio & Video — принят пользователем: 27 тестов.
- v0.1.1 Core Validation — принят пользователем: 9 тестов и CLI.
