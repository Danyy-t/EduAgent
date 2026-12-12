# Инвентаризация компонентов поставки

Снимок подготовлен 12.12.2026 по `pyproject.toml`, `uv.lock`, активной `.venv` CPython 3.12.10 x64, результатам a06 и доступным файлам модели. `uv.lock` не изменялся. Python wheels и их native-файлы не следует считать готовой к распространению автономной сборкой: права на некоторые бинарные компоненты и независимость от DLL Windows пока не подтверждены.

## Python и менеджер зависимостей

| Компонент | Назначение | Текущая проверенная версия/состояние |
|---|---|---|
| CPython x64 | Runtime проекта | 3.12.10; проверен в активном окружении |
| uv | Lock resolution/setup | 0.11.12; `uv lock --check --offline --cache-dir .uv-cache` успешно |
| Hatchling | Build backend из `pyproject.toml` | Требуется ровно 1.27.0; в текущей `.venv` отсутствует |
| PyInstaller | Build-time сборка onedir | Не находится в `uv.lock` и в текущей `.venv` отсутствует; runtime-зависимостью быть не должен |

Выбранные extras по `pyproject.toml`:

| Extra | Пакеты верхнего уровня | Роль |
|---|---|---|
| base | `pydantic==2.11.7`, `pydantic-settings==2.10.1`, `PyYAML==6.0.2`, `httpx==0.28.1`, `typer==0.16.0`, `rich==14.1.0`, `python-dotenv==1.2.4` | Модели, конфигурация, HTTP-клиент, CLI |
| `documents` | `PyMuPDF==1.26.3`, `python-docx==1.2.0`, `python-pptx==1.0.2`, `openpyxl==3.1.5`, `Pillow==11.3.0`, `beautifulsoup4==4.13.4` | PDF, Office, таблицы, изображения и HTML |
| `local-ai` | `Pillow==11.3.0` | Подготовка изображений для локального Vision |
| `asr` | `faster-whisper==1.2.1`, `av>=11,<19` (lock: `av==18.1.1`) и locked closure CTranslate2/NumPy/ONNX Runtime/tokenizers | ASR и локальная обработка аудио |
| `postgres` | `SQLAlchemy>=2.0,<2.1` (lock: 2.0.59), `psycopg[binary]>=3.2,<4` (lock: 3.3.10) | Подключение к PostgreSQL |
| `test` | `pytest==8.4.1`, `pytest-cov==6.2.1` | Только тесты; setup включает extra по `-WithTests` |

Проверяемый хешированный runtime-export для Windows x64/Python 3.12 с base, documents, local-ai, asr и postgres: [requirements/runtime-windows-py312-x64.txt](../requirements/runtime-windows-py312-x64.txt). Он исключает проектный wheel и тестовый extra, содержит транзитивные pins и hashes. Для установки самого wheel offline builder отдельно формирует wheel EduAgent. Файл экспортирован локальным `uv export --locked --offline`; установка с `--no-index`, `--find-links` и `--require-hashes` проверяется `scripts/setup_offline.ps1`.

В выбранном target export зафиксированы 54 зависимости, включая транзитивные: `annotated-types 0.8.0`, `anyio 4.16.0`, `av 18.1.1`, `beautifulsoup4 4.13.4`, `certifi 2026.11.20`, `click 8.5.1`, `colorama 0.4.6`, `ctranslate2 4.9.2`, `et-xmlfile 2.0.0`, `faster-whisper 1.2.1`, `filelock 4.4.2`, `flatbuffers 25.12.19`, `fsspec 2026.9.0`, `greenlet 3.5.6`, `h11 0.16.0`, `hf-xet 1.8.2`, `httpcore 1.0.9`, `httpcore2 2.18.1`, `httpx 0.28.1`, `httpx2 2.18.1`, `huggingface-hub 2.7.0`, `idna 3.21`, `lxml 6.2.1`, `markdown-it-py 4.3.0`, `mdurl 0.1.2`, `numpy 2.5.5`, `onnxruntime 1.32.0`, `openpyxl 3.1.5`, `packaging 26.4`, `pillow 11.3.0`, `protobuf 7.37.0`, `psycopg 3.3.10`, `psycopg-binary 3.3.10`, `pydantic 2.11.7`, `pydantic-core 2.33.2`, `pydantic-settings 2.10.1`, `pygments 2.21.0`, `pymupdf 1.26.3`, `python-docx 1.2.0`, `python-dotenv 1.2.4`, `python-pptx 1.0.2`, `pyyaml 6.0.2`, `rich 14.1.0`, `shellingham 1.5.4`, `soupsieve 4.1.4`, `sqlalchemy 2.0.59`, `tokenizers 0.23.3`, `tqdm 4.70.1`, `truststore 0.10.5`, `typer 0.16.0`, `typing-extensions 4.16.0`, `typing-inspection 0.4.5`, `tzdata 2026.6`, `xlsxwriter 3.3.5`.

Версии непосредственно установленных runtime libraries в активной `.venv` совпадают с используемыми Windows marker-ветками lock export; отдельно присутствуют test packages из уже существующего developer environment. Проверка зависимостей прошла командой `uv pip check --python .venv\Scripts\python.exe --cache-dir .uv-cache`. Успешная проверка не означает clean-machine installation.

## Native libraries и DLL

В site-packages текущей `.venv` найдено 137 файлов `.dll`/`.pyd` суммарно 314 653 002 байта. Полные относительные пути, размеры и SHA-256 — в [NATIVE_RUNTIME_MANIFEST.md](NATIVE_RUNTIME_MANIFEST.md). Крупные/важные группы:

| Python package | Наблюдённые native files | Замечание для сборки |
|---|---|---|
| PyMuPDF 1.26.3 | `pymupdf/_mupdf.pyd`, `pymupdf/_extra.pyd`, `pymupdf/mupdfcpp64.dll` | Нужно собирать весь `pymupdf`, а не только совместимый `fitz` wrapper |
| Pillow 11.3.0 | 8 `.pyd`, включая imaging, WebP и AVIF | Нужны package binaries и DLL-зависимости |
| PyAV 18.1.1 | 49 `.pyd` плюс `av.libs` с 23 DLL | FFmpeg closure требует отдельной лицензионной проверки; содержит DLL libx264/libx265 |
| CTranslate2 4.9.2 | `ctranslate2.dll`, `_ext.pyd`, `libiomp5md.dll`, `cudnn64_9.dll` | GPU/CUDA DLL не являются гарантированно нужными; PyInstaller closure требует runtime-проверки |
| ONNX Runtime 1.32.0 | `onnxruntime.dll`, `onnxruntime_providers_shared.dll`, `.pyd` | Используется faster-whisper VAD path |
| Psycopg binary 3.3.10 | `.pyd` и `psycopg_binary.libs` (`libpq`, `libssl`, `libcrypto`) | Требуются для бинарного PostgreSQL driver; LGPL-3.0-only package metadata |
| NumPy 2.5.5 | `.pyd` и `numpy.libs` | Windows runtime DLL должны входить в результат или быть гарантированы целевым Windows |

Рядом с native модулями сборка может зависеть от Windows Universal CRT и Microsoft VC++ runtime. Их точную внешнюю зависимость на чистой Windows в этой среде проверить нельзя. PyInstaller output не запускался; hidden imports, metadata, native DLL и ресурсные файлы пока не прошли bundled verification.

## Системные программы, модели и конфигурации

| Компонент | Текущая среда/сохранённый прогон | Что требуется для автономной поставки |
|---|---|---|
| Ollama | Исторический a06: 0.40.21, доступ к loopback, `OLLAMA_NO_CLOUD=1`; текущая активная среда не обнаружила `ollama.exe` или живой модельный manifest в проверенных местах | Разрешённый standalone installer/portable files, закреплённая версия, исполняемый файл и SHA-256; запускается только loopback и только с `OLLAMA_NO_CLOUD=1` |
| Qwen 3.5 4B | a06: tag `qwen3.5:4b`, model digest `d8b0f5e9760cd1682034f292d7ef72ec46f432149be0df7574bf2d6e92e38c04`; текущая папка Ollama manifests/blobs недоступна/не найдена | Полный Ollama manifest и каждый layer blob, включая vision projector, с SHA-256. В builder есть проверка refs; `ollama pull` во время работы запрещён |
| faster-whisper base | `models/faster-whisper-base/`: `config.json` 2 309 B; `model.bin` 145 217 532 B; `tokenizer.json` 2 203 239 B; `vocabulary.txt` 459 861 B. Хеши каждого файла приведены ниже | В автономном архиве — все model/config/tokenizer assets; runtime не должен обращаться к Hugging Face |
| FFmpeg/FFprobe | Не найдены в PATH и проверенных каталожных местах в доступной среде. В сохранённом a06 видео/FFmpeg не требовались | Проверенная Windows x64 сборка, точная версия, весь DLL closure, license/source/notice для этой конфигурации |
| Tesseract | Не найден в PATH и проверенных каталогах текущей доступной среды. Исторический a06 фиксирует установленный Tesseract executable | Проверенные executable + native DLL, зафиксированная версия, `tessdata/rus.traineddata` и `eng.traineddata`, лицензии и hashes |
| Python/YAML configs | `configs/example.yaml`; `configs/local.yaml` (пути Tesseract очищены до обнаружения через PATH); `configs/teacher_demo.yaml` (ожидает `offline_payload`) | Поставляются относительными путями. PostgreSQL секрет только через `EDUAGENT_STORAGE_DSN`; Schema-create выключен |

Хеши ASR-файлов в текущем дереве:

| Файл | SHA-256 |
|---|---|
| `config.json` | `56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a` |
| `model.bin` | `d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9` |
| `tokenizer.json` | `fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab` |
| `vocabulary.txt` | `34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913` |

## Лицензии и решение по распространению

До формирования `EduAgent_Windows_Offline.zip` нужно отдельно подтвердить права и обязательные notices для конкретных бинарных файлов и модели. Указание лицензии в package metadata не заменяет проверку бинарной сборки и файлов, которые она включает.

| Компонент | Декларируемые условия/источник | Вывод для этой поставки |
|---|---|---|
| Ollama source/runtime | MIT upstream license | Текущий standalone executable отсутствует; в архив не включён |
| Qwen/Qwen3.5-4B | Apache-2.0 в upstream model repository; исторический Ollama blob — отдельно полученное quantized artifact | Модель сейчас отсутствует; требуется сохранить её layer licenses, model card/NOTICE, tag, digest и hashes |
| Systran/faster-whisper-base | upstream model card показывает MIT | Текущие файлы хранятся как локальная модель, но для архива нужны pinned revision, license и notices |
| Tesseract + `tessdata_fast` | Tesseract и tessdata_fast заявляют Apache-2.0; Windows executable от UB Mannheim — сторонняя сборка согласно upstream документации Tesseract | Конкретный installer/DLL set отсутствует, поэтому сборка и перечень лицензий не проверены |
| FFmpeg | Upstream допускает LGPL-2.1-or-later либо GPL-2-or-later в зависимости от build options | Исполняемый файл/конфигурация отсутствуют; нельзя включать неизвестную сборку до проверки build flags, исходников и notices |
| PyAV wheel 18.1.1 | Metadata PyAV сообщает BSD-3-Clause для Python binding; рядом поставлены FFmpeg DLL и x264/x265; исходники и бинарные условия требуют отдельного анализа | Не считать всю wheel closure BSD. PyInstaller и offline package blocked до проверки exact wheel/binary licenses и проекта; подготовить разрешённый альтернативный build, если требуется |
| PyMuPDF 1.26.3 | Package metadata сообщает dual license: GNU AGPL-3.0 либо коммерческая лицензия Artifex | Требуется выбрать допустимую для проекта ветку и выполнить её условия, прежде чем передавать wheel/PyInstaller binaries |
| Psycopg binary 3.3.10 | Package metadata: LGPL-3.0-only; в wheel есть license-файл | Перед bundled distribution сохранить license, соответствующий source/offer и проверить требования выбранного формата поставки |
| Python project dependencies | Версии/хеши зафиксированы в lock/export; отдельные лицензии транзитивных package metadata различаются | Передача review source не вендорит wheels; автономный wheelhouse требует полный generated THIRD-PARTY-NOTICES со всеми лицензиями/атрибуцией |

Проверяемые upstream ссылки: [Qwen3.5-4B model repository](https://huggingface.co/Qwen/Qwen3.5-4B), [faster-whisper-base model card](https://huggingface.co/Systran/faster-whisper-base), [Tesseract licensing and Windows downloads](https://github.com/tesseract-ocr/tessdoc/blob/main/Installation.md), [tessdata_fast license](https://github.com/tesseract-ocr/tessdata_fast/blob/main/LICENSE), [FFmpeg licensing checklist](https://www.ffmpeg.org/legal.html), [PyAV source metadata](https://github.com/PyAV-Org/PyAV/blob/master/pyproject.toml), [PyAV binary build notes](https://github.com/PyAV-Org/pyav-ffmpeg), [PyMuPDF licensing](https://pymupdf.readthedocs.io/en/latest/about.html#license-and-copyright), [Psycopg binary package](https://pypi.org/project/psycopg-binary/), [Ollama MIT license](https://github.com/ollama/ollama/blob/main/LICENSE).

По этой причине автономный ZIP не создан. Его нельзя объявить готовым, пока нет подтверждённого source/license closure, точных бинарников, полной модельной папки, собранных EXE и успешной проверки offline на другом Windows-компьютере.
