"""Typed YAML configuration loading and validation."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class AppConfig(StrictModel):
    name: str = "EduAgent"
    results_dir: Path = Path("results")
    cache_dir: Path = Path(".cache/eduagent")
    cache_enabled: bool = True
    cache_ttl_seconds: int = Field(86400, ge=0)
    parallelism: int = Field(4, ge=1, le=64)
    timeout_seconds: int = Field(60, ge=1, le=3600)
    enabled_stages: list[str] = Field(default_factory=lambda: ["inventory"])


class SourceConfig(StrictModel):
    kind: Literal["local", "http", "composite"] = "local"
    locations: list[str] = Field(default_factory=list)
    download_dir: Path = Path("downloads")
    max_download_bytes: int = Field(100_000_000, ge=1)
    allowed_hosts: list[str] = Field(default_factory=list)
    grouping_mode: Literal["file", "folder", "manifest", "filename", "auto"] = "auto"
    manifest_name: str = "eduagent-manifest.json"
    grouping_manifest_path: Path | None = None


class ExtractionConfig(StrictModel):
    ffmpeg_path: Path | None = None
    ffprobe_path: Path | None = None
    max_rows: int = Field(2000, ge=1)
    max_columns: int = Field(200, ge=1)
    max_pdf_pages: int = Field(500, ge=1)
    render_pdf_pages: bool = True
    min_page_text_chars: int = Field(30, ge=0)
    audio_segment_seconds: int = Field(600, ge=1)
    audio_segment_overlap_seconds: float = Field(0, ge=0)
    audio_stream_languages: list[str] = Field(default_factory=list)
    audio_stream_selection: Literal["all", "language"] = "all"
    video_profile: Literal["fast", "balanced", "detailed"] = "balanced"
    video_scene_detection: bool = True
    video_deduplicate_frames: bool = False
    video_frame_interval_seconds: float = Field(10, gt=0)
    max_video_frames: int = Field(100, ge=1)
    max_nesting_depth: int = Field(5, ge=1, le=20)
    max_nested_objects: int = Field(500, ge=1)
    max_embedded_object_bytes: int = Field(100_000_000, ge=1)
    max_extracted_total_bytes: int = Field(1_000_000_000, ge=1)
    max_archive_files: int = Field(5000, ge=1)
    max_archive_expanded_bytes: int = Field(500_000_000, ge=1)
    grouping_depth: int = Field(1, ge=1)
    filename_pattern: str = "{stem}"


class OCRConfig(StrictModel):
    enabled: bool = False
    executable: Path | None = None
    tessdata_dir: Path | None = None
    languages: list[str] = Field(default_factory=lambda: ["rus", "eng"])
    timeout_seconds: int = Field(30, ge=1, le=1800)
    max_image_bytes: int = Field(20_000_000, ge=1)
    min_mean_confidence: float = Field(25, ge=0, le=100)
    preprocess: Literal["none", "grayscale", "contrast", "binarize"] = "grayscale"
    scale: float = Field(1.5, ge=1, le=4)


class ASRConfig(StrictModel):
    enabled: bool = False
    model_path: Path | None = None
    model_id: str = "Systran/faster-whisper-base"
    device: Literal["cpu"] = "cpu"
    compute_type: Literal["int8", "int8_float32", "float32"] = "int8"
    language: str | None = None
    timeout_seconds: int = Field(900, ge=1, le=7200)
    cpu_threads: int = Field(4, ge=1, le=64)
    beam_size: int = Field(3, ge=1, le=10)
    low_confidence_logprob: float = Field(-1.0, ge=-10, le=0)
    isolate_process: bool = True


class VisionConfig(StrictModel):
    enabled: bool = True
    model: str | None = None
    max_edge: int = Field(1280, ge=64, le=4096)
    max_bytes: int = Field(12_000_000, ge=1)
    max_pixels: int = Field(40_000_000, ge=1)
    max_frames_per_video: int = Field(12, ge=0, le=500)
    max_artifacts_per_material: int = Field(100, ge=0, le=5000)
    near_duplicate_hash_distance: int = Field(2, ge=0, le=16)


class MultimodalConfig(StrictModel):
    ocr: OCRConfig = Field(default_factory=OCRConfig)
    asr: ASRConfig = Field(default_factory=ASRConfig)
    vision: VisionConfig = Field(default_factory=VisionConfig)
    overall_budget_seconds: int = Field(5400, ge=1, le=7200)
    cache_enabled: bool = True
    cache_dir: Path = Path(".cache/eduagent/multimodal")
    continue_on_error: bool = True


class AnalysisConfig(StrictModel):
    enabled: bool = True
    model: str | None = None
    output_dir: Path = Path("results/analysis")
    cache_dir: Path = Path(".cache/eduagent/analysis")
    cache_enabled: bool = True
    overall_budget_seconds: int = Field(3600, ge=1, le=7200)
    per_material_seconds: int = Field(300, ge=1, le=3600)
    max_chunks: int = Field(6, ge=1, le=32)
    chunk_chars: int = Field(3000, ge=500, le=12000)
    max_aggregate_chars: int = Field(8000, ge=1000, le=20000)
    reserve_context_tokens: int = Field(1000, ge=128, le=8192)
    minimum_content_chars: int = Field(50, ge=0, le=10000)
    num_predict: int = Field(512, ge=64, le=8192)
    lesson_types: list[str] = Field(default_factory=lambda: [
        "theory", "practice", "laboratory", "assessment", "mixed", "other", "unknown",
    ])

    @field_validator("lesson_types")
    @classmethod
    def lesson_types_are_unique(cls, values):
        normalized=[value.strip().casefold() for value in values]
        if not values or any(not value for value in normalized) or len(set(normalized))!=len(normalized):
            raise ValueError("analysis.lesson_types must contain unique non-empty labels")
        if "unknown" not in normalized:
            raise ValueError("analysis.lesson_types must include 'unknown'")
        return [value.strip() for value in values]


class ModerationConfig(StrictModel):
    enabled: bool = True
    requirements_path: Path | None = None
    output_dir: Path = Path("results/moderation")
    cache_dir: Path = Path(".cache/eduagent/moderation")
    cache_enabled: bool = True
    model: str | None = None
    overall_budget_seconds: int = Field(3600, ge=1, le=7200)
    per_material_seconds: int = Field(180, ge=1, le=3600)
    max_chunks: int = Field(4, ge=1, le=16)
    chunk_chars: int = Field(2400, ge=300, le=10000)
    reserve_context_tokens: int = Field(1000, ge=128, le=8192)
    max_policy_chunk_chars: int = Field(5000, ge=500, le=20000)
    score_method: Literal["explicit_weights_or_equal_checked"] = "explicit_weights_or_equal_checked"
    unknown_criteria_policy: Literal["needs_review"] = "needs_review"

    @field_validator("requirements_path", mode="before")
    @classmethod
    def empty_requirements_is_none(cls, value):
        return None if value in (None, "") else value


class StorageConfig(StrictModel):
    dsn_env: str = "EDUAGENT_STORAGE_DSN"
    schema_name: str = Field("eduagent", alias="schema", serialization_alias="schema")
    connect_timeout_seconds: int = Field(5, ge=1, le=120)
    enabled: bool = True
    allow_schema_create: bool = False

    @field_validator("schema_name")
    @classmethod
    def schema_is_safe_identifier(cls, value: str) -> str:
        import re
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", value):
            raise ValueError("storage.schema must be a simple PostgreSQL identifier (1-63 chars)")
        return value

    @property
    def schema(self) -> str:
        """Backward-compatible Python accessor; YAML continues to use `schema`."""
        return self.schema_name


class AIModelRoute(StrictModel):
    provider: Literal['gemini','openai','openrouter','ollama']
    model: str
    api_key_env: str | None = None
    base_url: str | None = None

class AIConfig(StrictModel):
    provider: Literal["gemini", "openai", "openrouter", "ollama", "mock"] = "openai"
    mode: Literal["offline", "local", "cloud"] = "offline"
    api_key_env: str = "EDUAGENT_PROVIDER_API_KEY"
    base_url: str | None = None
    models: dict[str, str] = Field(default_factory=lambda: {"default": ""})
    routes: dict[str, AIModelRoute] = Field(default_factory=dict)
    max_retries: int = Field(2, ge=0, le=8)
    max_concurrency: int = Field(2, ge=1, le=32)
    max_requests: int | None = Field(default=None, ge=1)
    rate_limit_per_minute: int = Field(30, ge=1)
    allow_fallback: bool = False
    fallback_provider: Literal["gemini", "openai", "openrouter", "ollama"] | None = None
    temperature: float = Field(0.1, ge=0, le=2)
    max_output_tokens: int = Field(3000, ge=1, le=100_000)
    cloud_enabled: bool = False
    num_ctx: int = Field(4096, ge=256, le=131072)
    num_predict: int = Field(512, ge=1, le=32768)
    think: bool = False
    keep_alive: str = "10m"
    timeout_seconds: int = Field(120, ge=1, le=3600)
    overall_budget_seconds: int = Field(6600, ge=1, le=7200)
    max_input_chars: int = Field(12000, ge=256)
    cache_enabled: bool = True
    cache_dir: Path = Path(".cache/eduagent/ai")
    model_roles: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def enforce_local_only(self):
        if self.mode == "cloud":
            raise ValueError("Cloud AI mode is disabled by the project's LOCAL FIRST policy")
        if self.mode == "local":
            from urllib.parse import urlparse
            import ipaddress
            if self.provider != "ollama":
                raise ValueError("ai.mode=local requires provider=ollama")
            if self.cloud_enabled or self.allow_fallback or self.fallback_provider:
                raise ValueError("Local AI mode forbids cloud and provider fallback")
            parsed = urlparse(self.base_url or "http://127.0.0.1:11434")
            if parsed.scheme != "http" or not parsed.hostname:
                raise ValueError("Local Ollama base_url must be an http loopback URL")
            try: loopback = ipaddress.ip_address(parsed.hostname).is_loopback
            except ValueError: loopback = parsed.hostname.lower() == "localhost"
            if not loopback:
                raise ValueError("Local Ollama base_url must be a loopback host")
            if any(route.provider != "ollama" for route in self.routes.values()):
                raise ValueError("Local AI routes must all use Ollama")
        return self


class EduAgentConfig(StrictModel):
    app: AppConfig = Field(default_factory=AppConfig)
    source: SourceConfig = Field(default_factory=SourceConfig)
    extraction: ExtractionConfig = Field(default_factory=ExtractionConfig)
    methodology_path: Path | None = None
    storage: StorageConfig = Field(default_factory=StorageConfig)
    ai: AIConfig = Field(default_factory=AIConfig)
    multimodal: MultimodalConfig = Field(default_factory=MultimodalConfig)
    analysis: AnalysisConfig = Field(default_factory=AnalysisConfig)
    moderation: ModerationConfig = Field(default_factory=ModerationConfig)

    @field_validator("methodology_path", mode="before")
    @classmethod
    def empty_methodology_is_none(cls, value):
        return None if value in (None, "") else value


def load_config(path: str | Path) -> EduAgentConfig:
    """Load a YAML file; relative paths are interpreted from its parent directory."""
    config_path = Path(path).expanduser().resolve()
    # Load a project-local .env only when present; never override variables supplied by the shell.
    try:
        from dotenv import load_dotenv
        for parent in (config_path.parent, *config_path.parents):
            env_file=parent/'.env'
            if env_file.is_file():load_dotenv(env_file,override=False);break
    except ImportError:
        pass
    raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError("Configuration root must be a YAML mapping")
    cfg = EduAgentConfig.model_validate(raw)
    for field in ("results_dir", "cache_dir"):
        value = getattr(cfg.app, field)
        if not value.is_absolute():
            setattr(cfg.app, field, (config_path.parent / value).resolve())
    if not cfg.source.download_dir.is_absolute():
        cfg.source.download_dir = (config_path.parent / cfg.source.download_dir).resolve()
    if cfg.source.grouping_manifest_path and not cfg.source.grouping_manifest_path.is_absolute():
        cfg.source.grouping_manifest_path=(config_path.parent/cfg.source.grouping_manifest_path).resolve()
    if not cfg.ai.cache_dir.is_absolute():
        cfg.ai.cache_dir = (config_path.parent / cfg.ai.cache_dir).resolve()
    if not cfg.multimodal.cache_dir.is_absolute():
        cfg.multimodal.cache_dir = (config_path.parent / cfg.multimodal.cache_dir).resolve()
    for field in ("output_dir", "cache_dir"):
        value=getattr(cfg.analysis,field)
        if not value.is_absolute():setattr(cfg.analysis,field,(config_path.parent/value).resolve())
    for field in ("output_dir", "cache_dir"):
        value=getattr(cfg.moderation,field)
        if not value.is_absolute():setattr(cfg.moderation,field,(config_path.parent/value).resolve())
    for section, field_name in ((cfg.multimodal.ocr, "executable"),
                                (cfg.multimodal.ocr, "tessdata_dir"),
                                (cfg.multimodal.asr, "model_path")):
        value=getattr(section,field_name)
        if value is not None and not value.is_absolute():
            setattr(section,field_name,(config_path.parent/value).resolve())
    if cfg.methodology_path and not cfg.methodology_path.is_absolute():
        cfg.methodology_path = (config_path.parent / cfg.methodology_path).resolve()
    if cfg.moderation.requirements_path and not cfg.moderation.requirements_path.is_absolute():
        cfg.moderation.requirements_path=(config_path.parent/cfg.moderation.requirements_path).resolve()
    elif cfg.moderation.requirements_path is None and cfg.methodology_path:
        # Backward compatible with the original project-level path field.
        cfg.moderation.requirements_path=cfg.methodology_path
    return cfg


def secret_from_env(name: str) -> str | None:
    """Read a secret on demand; never include its value in config representations/logs."""
    return os.environ.get(name) or None
