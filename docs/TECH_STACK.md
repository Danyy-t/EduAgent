# Технологический стек

Цель: Windows 10, Python 3.12, компьютер уровня i7-8700 и 32 GB RAM, без обязательной дискретной видеокарты. Рабочая стратегия — CPU-first; результаты домашнего host benchmark нельзя переносить на конкурсную машину.

| Область | Технология | Текущее состояние |
|---|---|---|
| Python/config/contracts | Python 3.12, YAML, Pydantic v2, `.venv`, `uv.lock` | Основной проект и строгая конфигурация |
| Извлечение | Существующие Python extractors, PyMuPDF, python-docx, python-pptx, openpyxl, Pillow, FFmpeg | v0.2.7 завершён, не переписывается |
| Локальная LLM | Ollama HTTP API, `qwen3.5:4b` | Локальный provider реализован; model host check нужен для каждого нового этапа |
| AI response/cache | Ollama JSON Schema, Pydantic, SHA-256 atomic cache | Реальные inference/cache replay подтверждены host; после текущих coverage/provenance/prompt fixes требуется короткий repeat |
| OCR | Tesseract 5.4.0, `rus/eng/osd` | Пользователь подтвердил установку и OCR host run на v0.3.2 |
| ASR | Faster Whisper 1.2.1, CTranslate2 4.9.2, PyAV 18.1.1, CPU INT8 | Мультиязычная Base модель локально; host transcription v0.3.2 подтверждён |
| Material Analysis | Один `AnalyticalRecord`, `MaterialAnalysisAgent`, versioned prompt set | Реальная offline Ollama-проверка пользователя подтверждена; в host run до стабилизационных поправок subject/topic string-match 90.91%/90%, малая выборка, требуется короткий rerun |
| Хранение текущих результатов | Atomic JSON/JSONL/CSV, файловый AI cache | Resume, force, checkpoints |
| Database | PostgreSQL + SQLAlchemy + psycopg | Следующий этап v0.4; не включён в текущий кодовый этап |
| Education graph/UI/reporting | NetworkX/аналог, Streamlit и отчётные средства | Более поздние этапы, не добавлялись |

## Конфигурация Material Analysis

`configs/local.yaml` задаёт модель, отдельный каталог выходов/cache, общий и на материал budgets, max chunks, размер chunk, aggregate/input limits, reserved context, `num_predict` и lesson type taxonomy. Запросы последовательны (`max_concurrency: 1`), `think: false`, модель не скачивается. Парсинг/запись аналитического содержания разделены: `content` детерминирован, interpretation получена только от Ollama.

## Ранее подтверждённый v0.3.2 host benchmark

Пользователь подтвердил локальный OCR/ASR/Vision pipeline и repeat cache. Первый проход: 11 success, 30 hits/2 misses, 10.3004 с при ранее прогретых OCR/Vision; второй: 32 hits/0 misses, 1.559 с. Это не cold start и не Material Analysis. Сведения о точной версии ASR зависимостей — в [DEVELOPMENT_STATUS.md](DEVELOPMENT_STATUS.md).

## Offline deployment

На целевой машине заранее установить Ollama и перенести установленный model store, Windows/Python installers и wheels до отключения сети. Проверить `ollama list` и `eduagent ai doctor`. Для offline run выставить `OLLAMA_NO_CLOUD=1`, `HF_HUB_OFFLINE=1` и фактически отключить внешний интернет. Проект не скачивает model weights. Portable bundle отложен на v1.0.
