# Third-party notices and redistribution status

This document records the component families used by EduAgent and the redistribution state for this delivery review. It is not a license grant, legal opinion, or confirmation that any unavailable binary is cleared for redistribution. The teacher review archive contains source/configuration/demo evidence only; it does not bundle Python wheels, PyMuPDF/PyAV binaries, Ollama, models, FFmpeg or Tesseract.

## Runtime packages

Exact locked packages and the platform-specific runtime hash export are listed in [COMPONENT_INVENTORY.md](COMPONENT_INVENTORY.md) and [runtime requirements](../requirements/runtime-windows-py312-x64.txt). The selected `uv` runtime resolution includes 54 Windows CPython 3.12 packages. License information below is from the installed package metadata or the official upstream source and must be checked against the selected binary artifacts before redistributing them.

| Component | Declared license/source | Redistribution notes |
|---|---|---|
| PyMuPDF 1.26.3 | Dual licensed: GNU AGPL-3.0 or Artifex Commercial License | Select a permitted license path for the intended distribution; no PyMuPDF binary is included in the review archive |
| PyAV 18.1.1 | BSD-3-Clause for Python bindings; wheel contains bundled FFmpeg libraries/codecs | Exact DLL licensing/build options must be reviewed as a whole; no bundled wheel/DLL is included in the review archive |
| Psycopg / psycopg-binary 3.3.10 | LGPL-3.0-only package metadata | Preserve license and applicable notices/source offer if redistributing the wheel closure |
| Pillow 11.3.0 | MIT-CMU | Include upstream license/attribution when binaries are redistributed |
| faster-whisper 1.2.1 / CTranslate2 4.9.2 | MIT package metadata | Include upstream license files and all transitive dependency notices |
| SQLAlchemy 2.0.59 | MIT | Include upstream license if bundled |
| python-docx 1.2.0 / python-pptx 1.0.2 | MIT | Include upstream license if bundled |
| openpyxl 3.1.5 | MIT | Include upstream license if bundled |
| BeautifulSoup 4.13.4 | MIT | Include upstream license if bundled |
| Pydantic 2.11.7 / pydantic-settings 2.10.1 | MIT | Include upstream license if bundled |
| PyYAML 6.0.2 / HTTPX 0.28.1 / python-dotenv 1.2.4 | MIT / BSD-3-Clause / BSD-3-Clause package metadata | Include upstream license if bundled |
| NumPy 2.5.5 / ONNX Runtime 1.32.0 | Multi-license expression / MIT package metadata | Preserve notices for nested code and native dependencies |

These are not all dependencies: the pinned transitive closure is in the runtime requirements file. The offline payload builder checks a non-empty `LICENSES` directory and also requires `LICENSES/REDISTRIBUTION_REVIEW_COMPLETE.txt`. That approval marker is intentionally absent; the builder does not create it or generate notices automatically. A future release must include an actual notice set for every included wheel and native file after the exact binaries are reviewed.

## External tools and model assets

| Component | Upstream license information | Current handling |
|---|---|---|
| Ollama standalone | MIT in the upstream repository | No executable present or copied; version/digest must be pinned in any future bundle |
| Qwen3.5-4B model | Upstream model repository declares Apache-2.0 | Historical Ollama model digest is recorded in component inventory; model manifest/blobs are absent now, so no weights are copied |
| Systran/faster-whisper-base | Upstream model card declares MIT | Local files stay in the working tree; excluded from review ZIP and not copied to an offline ZIP |
| Tesseract engine | Apache-2.0 upstream; Windows installer is a third-party build | No executable/DLL is copied; exact installer closure and notices need review |
| `tessdata_fast` rus/eng models | Apache-2.0 upstream repository | Files are not present in the available environment and are not copied |
| FFmpeg/FFprobe | LGPL-2.1-or-later or GPL-2-or-later depending on build options | Binaries and configure/build provenance are absent; no build is copied |

The official project/model references are linked in [COMPONENT_INVENTORY.md](COMPONENT_INVENTORY.md). FFmpeg licensing depends on the actual build, not only on the name `ffmpeg.exe`.

## Binary distribution hold

The current offline/standalone distribution is not cleared for release. At least PyMuPDF's dual AGPL/commercial terms and PyAV's FFmpeg DLL closure need a deliberate distribution decision and complete notices. Build tooling must not package the present PyAV closure as if all native files were covered by the Python package's BSD metadata. If an acceptable configuration cannot be established, use a separately prepared, verified compliant runtime or omit the affected optional function only after confirming that the competition task still works.

The standalone builder has the same documented-clearance gate at `distribution_review/REDISTRIBUTION_REVIEW_COMPLETE.txt`. Neither approval marker is present. No `EduAgent_Windows_Offline.zip` is created while these conditions remain unresolved.
