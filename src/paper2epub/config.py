"""Single source of truth for every EPUB knob.

``config/epub.toml`` holds the whole configuration; this module turns it into
typed dataclasses, rejects unknown options (typos would otherwise silently fall
back to defaults) and applies ``--set a.b=value`` overrides from the CLI.

The real file is git-ignored. ``config/sample.epub.toml`` is the committed
template and is used as-is when no local configuration exists.
"""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from types import NoneType, UnionType
from typing import Any, Union, get_args, get_origin, get_type_hints

CONFIG_SEARCH_PATH = (
    "config/epub.toml",
    "config/sample.epub.toml",
    "epub.toml",
    "sample.epub.toml",
)

DEFAULT_EXTENSIONS = {
    "audio/mp4": ".m4a",
    "audio/aac": ".aac",
    "audio/mpeg": ".mp3",
    "audio/ogg": ".ogg",
    "audio/wav": ".wav",
    "audio/webm": ".weba",
}

LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})

DEFAULT_BLOCK_TYPES = {
    "main_title": "heading:1",
    "subtitle": "subtitle",
    "chapter_title": "heading:1",
    "section_title": "heading:2",
    "improved_author_info": "byline",
    "watermark": "skip",
}


class ConfigError(ValueError):
    """Raised when the configuration file is malformed."""


@dataclass(slots=True)
class InputConfig:
    directory: str = "responses"
    pattern: str = "response_*.json"
    manifest: str = ""             # empty -> <directory>/manifest.json when present
    database: str = ""             # SQLite file with an items table; wins over directory


@dataclass(slots=True)
class BookConfig:
    title: str = ""
    subtitle: str = ""
    authors: list[str] = field(default_factory=list)
    language: str = "en"
    identifier: str = ""
    publisher: str = ""
    description: str = ""
    subjects: list[str] = field(default_factory=list)
    rights: str = ""
    date: str = ""
    series: str = ""
    series_index: float | None = None
    cover_image: str = ""
    modified: str = ""


@dataclass(slots=True)
class StructureConfig:
    block_types: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_BLOCK_TYPES))
    nav_title: str = "Contents"
    split_heading_level: int = 1
    split_on_page_break: bool = False
    text_source: str = "raw"
    skip_empty: bool = True


@dataclass(slots=True)
class OverlayConfig:
    enabled: bool = True
    granularity: str = "word"
    active_class: str = "-epub-media-overlay-active"
    playback_active_class: str = "-epub-media-overlay-playing"
    highlight_color: str = "#ffe082"
    block_fallback: bool = True


@dataclass(slots=True)
class AudioConfig:
    directory: str = "audio"
    duration_source: str = "auto"
    extensions: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_EXTENSIONS))


@dataclass(slots=True)
class PackagingConfig:
    output: str = "dist/book.epub"
    epub_version: str = "3.0"
    compression_level: int = 6
    store_extensions: list[str] = field(
        default_factory=lambda: [
            ".m4a", ".mp4", ".aac", ".mp3", ".ogg", ".wav", ".weba",
            ".jpg", ".jpeg", ".png", ".gif", ".webp",
        ]
    )
    reproducible: bool = True
    include_nav_in_spine: bool = True
    include_page_list: bool = True


@dataclass(slots=True)
class StyleConfig:
    css_file: str = ""
    font_family: str = 'Georgia, "Iowan Old Style", "Palatino Linotype", serif'
    font_size: str = "1em"
    line_height: float = 1.5
    text_align: str = "justify"
    max_width: str = "36em"
    heading_font_family: str = 'Helvetica, Arial, sans-serif'
    text_color: str = "#111111"
    background_color: str = "#ffffff"
    indent_first_line: bool = True


@dataclass(slots=True)
class AccessibilityConfig:
    include_metadata: bool = True
    summary: str = ""


@dataclass(slots=True)
class PipelineConfig:
    workdir: str = ""              # empty -> <output dir>/.paper2epub
    keep_artifacts: bool = True    # False removes the work dir after a full build
    resume: bool = True            # False ignores checkpoints: every step runs
    workers: int = 0               # 0 = serial; >1 overlaps file I/O


@dataclass(slots=True)
class LogConfig:
    enabled: bool = True
    file: str = "logs/paper2epub.log"
    level: str = "INFO"
    max_bytes: int = 262_144
    backups: int = 3
    console: bool = False


@dataclass(slots=True)
class EpubConfig:
    input: InputConfig = field(default_factory=InputConfig)
    book: BookConfig = field(default_factory=BookConfig)
    structure: StructureConfig = field(default_factory=StructureConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)
    audio: AudioConfig = field(default_factory=AudioConfig)
    packaging: PackagingConfig = field(default_factory=PackagingConfig)
    style: StyleConfig = field(default_factory=StyleConfig)
    accessibility: AccessibilityConfig = field(default_factory=AccessibilityConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)
    logging: LogConfig = field(default_factory=LogConfig)

    def to_mapping(self) -> dict[str, Any]:
        return asdict(self)


SECTIONS: dict[str, type] = {
    "input": InputConfig,
    "book": BookConfig,
    "structure": StructureConfig,
    "overlay": OverlayConfig,
    "audio": AudioConfig,
    "packaging": PackagingConfig,
    "style": StyleConfig,
    "accessibility": AccessibilityConfig,
    "pipeline": PipelineConfig,
    "logging": LogConfig,
}


def _coerce(annotation: Any, value: Any, path: str, errors: list[str]) -> Any:
    """Convert a TOML value to the annotated type, recording a readable error."""
    if annotation is bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.strip().lower() in {"true", "false"}:
            return value.strip().lower() == "true"
        errors.append(f"{path}: expected a boolean (true/false)")
        return None
    if annotation is int:
        if isinstance(value, int) and not isinstance(value, bool):
            return value
        errors.append(f"{path}: expected an integer")
        return None
    if annotation is float:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return float(value)
        errors.append(f"{path}: expected a number")
        return None
    if annotation is str:
        if isinstance(value, str):
            return value
        errors.append(f"{path}: expected a string")
        return None

    origin = get_origin(annotation)
    if origin in (Union, UnionType):
        options = [arg for arg in get_args(annotation) if arg is not NoneType]
        if value is None:
            return None
        for option in options:
            sub_errors: list[str] = []
            converted = _coerce(option, value, path, sub_errors)
            if not sub_errors:
                return converted
        errors.append(f"{path}: value {value!r} does not match {annotation}")
        return None
    if origin is list:
        (item_type,) = get_args(annotation) or (str,)
        if not isinstance(value, list):
            errors.append(f"{path}: expected a list")
            return None
        return [
            _coerce(item_type, item, f"{path}[{index}]", errors)
            for index, item in enumerate(value)
        ]
    if origin is dict:
        key_type, value_type = get_args(annotation)
        if not isinstance(value, Mapping):
            errors.append(f"{path}: expected a table/mapping")
            return None
        result = {}
        for key, item in value.items():
            converted_key = _coerce(key_type, key, f"{path}.{key}", errors)
            result[converted_key] = _coerce(value_type, item, f"{path}.{key}", errors)
        return result

    errors.append(f"{path}: unsupported option type {annotation}")
    return None


def _build_section(cls: type, data: Any, path: str, errors: list[str]) -> Any:
    if not isinstance(data, Mapping):
        errors.append(f"{path}: expected a table")
        return cls()
    hints = get_type_hints(cls)
    known = {f.name for f in fields(cls)}
    for key in sorted(set(data) - known):
        errors.append(f"{path}.{key}: unknown option")
    kwargs = {
        name: _coerce(hints[name], data[name], f"{path}.{name}", errors)
        for name in data
        if name in known
    }
    return cls(**kwargs)


def _from_mapping(data: Mapping[str, Any]) -> EpubConfig:
    errors: list[str] = []
    for key in sorted(set(data) - set(SECTIONS)):
        errors.append(f"{key}: unknown configuration section")

    sections = {
        name: _build_section(cls, data.get(name, {}), name, errors)
        for name, cls in SECTIONS.items()
    }
    config = EpubConfig(**sections)
    errors.extend(validate(config))
    if errors:
        raise ConfigError("invalid configuration:\n  " + "\n  ".join(errors))
    return config


def validate(config: EpubConfig) -> list[str]:
    """Return a list of human-readable problems with ``config``."""
    problems: list[str] = []
    overlay, packaging, structure = config.overlay, config.packaging, config.structure
    logs = config.logging

    if overlay.granularity not in {"word", "block"}:
        problems.append("overlay.granularity: expected 'word' or 'block'")
    if not overlay.active_class:
        problems.append("overlay.active_class: must not be empty")
    if config.audio.duration_source not in {"auto", "container", "metadata"}:
        problems.append("audio.duration_source: expected 'auto', 'container' or 'metadata'")
    if structure.text_source not in {"raw", "transcript"}:
        problems.append("structure.text_source: expected 'raw' or 'transcript'")
    if not 1 <= structure.split_heading_level <= 6:
        problems.append("structure.split_heading_level: expected 1-6")
    if packaging.epub_version not in {"3.0", "3.3"}:
        problems.append("packaging.epub_version: expected '3.0' or '3.3'")
    if not 0 <= packaging.compression_level <= 9:
        problems.append("packaging.compression_level: expected 0-9")
    if not packaging.output.lower().endswith(".epub"):
        problems.append("packaging.output: output file must end with '.epub'")
    for kind, role in structure.block_types.items():
        if not _is_valid_role(role):
            problems.append(
                f"structure.block_types.{kind}: {role!r} is not one of "
                "'skip', 'paragraph', 'heading[:N]' or a CSS class name"
            )
    for media_type in config.audio.extensions:
        if "/" not in media_type:
            problems.append(f"audio.extensions.{media_type}: not a media type")
    if logs.level.strip().upper() not in LOG_LEVELS:
        problems.append(
            f"logging.level: expected one of {', '.join(sorted(LOG_LEVELS))}"
        )
    if config.pipeline.workers < 0:
        problems.append("pipeline.workers: expected 0 or more")
    if logs.max_bytes < 1024:
        problems.append("logging.max_bytes: expected at least 1024")
    if logs.backups < 1:
        problems.append("logging.backups: expected at least 1")
    return problems


def _is_valid_role(role: str) -> bool:
    value = role.strip().lower()
    if value in {"skip", "paragraph", "heading"}:
        return True
    if value.startswith("heading:"):
        return value.split(":", 1)[1].isdigit()
    return value.replace("-", "").replace("_", "").isalnum()


def _read_config_file(path: Path) -> dict[str, Any]:
    suffix = path.suffix.lower()
    if suffix == ".toml":
        with path.open("rb") as handle:
            return tomllib.load(handle)
    text = path.read_text(encoding="utf-8")
    if suffix == ".json":
        return json.loads(text)
    if suffix in {".yaml", ".yml"}:
        try:
            import yaml  # type: ignore[import-not-found]
        except ModuleNotFoundError as exc:  # pragma: no cover - optional dependency
            raise ConfigError(
                f"{path}: reading YAML needs PyYAML (pip install 'paper2epub[yaml]')"
            ) from exc
        return yaml.safe_load(text) or {}
    raise ConfigError(f"{path}: unsupported configuration format (use .toml, .json or .yaml)")


def parse_override(text: str) -> tuple[list[str], Any]:
    """Parse ``a.b=value`` into a key path and a typed value."""
    key, separator, raw = text.partition("=")
    if not separator or not key.strip():
        raise ConfigError(f"--set {text!r}: expected 'section.option=value'")
    try:
        value = json.loads(raw)
    except json.JSONDecodeError:
        value = raw.strip()
    return [part.strip() for part in key.strip().split(".")], value


def _apply_override(data: dict[str, Any], path: list[str], value: Any) -> None:
    target = data
    for depth, part in enumerate(path[:-1]):
        node = target.get(part)
        if not isinstance(node, dict):
            if node is not None:
                raise ConfigError(f"--set {'.'.join(path)}: {part!r} is not a table")
            node = target[part] = {}
        target = node
    target[path[-1]] = value


def find_config_file(start: Path | None = None) -> Path | None:
    root = start or Path.cwd()
    for candidate in CONFIG_SEARCH_PATH:
        path = root / candidate
        if path.is_file():
            return path
    return None


def load_config(
    path: str | Path | None = None,
    overrides: list[str] | tuple[str, ...] = (),
) -> EpubConfig:
    """Load the configuration file (if any) and apply CLI overrides."""
    data: dict[str, Any] = {}
    if path is not None:
        config_path = Path(path)
        if not config_path.is_file():
            raise ConfigError(f"configuration file not found: {config_path}")
    else:
        config_path = find_config_file()
    if config_path is not None:
        data = _read_config_file(config_path)
        if not isinstance(data, dict):
            raise ConfigError(f"{config_path}: top level must be a table")

    for override in overrides:
        keys, value = parse_override(override)
        _apply_override(data, keys, value)
    return _from_mapping(data)
