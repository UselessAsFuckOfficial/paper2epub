"""Optional ``manifest.json`` describing the book's blocks.

Paper2Audio can emit a compact index next to the responses. When it is present
it is authoritative for block order, text and heading level, and it may describe
blocks that have no response at all - those are rendered without narration.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
DISABLED = {"none", "off", "false"}


class ManifestError(RuntimeError):
    """Raised when a manifest exists but cannot be used."""


@dataclass(frozen=True, slots=True)
class ManifestBlock:
    id: str
    index: int
    kind: str
    content: str
    raw: str
    page: int
    heading_level: int | None
    no_audio: bool


@dataclass(frozen=True, slots=True)
class Manifest:
    path: Path
    base_id: str
    blocks: tuple[ManifestBlock, ...]


def resolve(config: Any) -> Path | None:
    """The manifest to use: ``input.manifest``, else ``manifest.json`` if present."""
    configured = str(config.input.manifest).strip()
    if configured.lower() in DISABLED:
        return None
    if configured:
        path = Path(configured).expanduser()
        if not path.is_file():
            raise ManifestError(f"manifest not found: {path}")
        return path
    candidate = Path(config.input.directory) / "manifest.json"
    return candidate if candidate.is_file() else None


def load(path: Path) -> Manifest:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ManifestError(f"{path}: cannot read manifest ({exc})") from exc
    if not isinstance(payload, dict):
        raise ManifestError(f"{path}: expected a JSON object")

    version = payload.get("schemaVersion")
    if version != SCHEMA_VERSION:
        raise ManifestError(
            f"{path}: unsupported schemaVersion {version!r} "
            f"(this build understands {SCHEMA_VERSION})"
        )

    entries = payload.get("blocks")
    if not isinstance(entries, list) or not entries:
        raise ManifestError(f"{path}: 'blocks' must be a non-empty list")

    blocks: list[ManifestBlock] = []
    for position, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ManifestError(f"{path}: block {position} is not an object")
        block_id = str(entry.get("id") or "").strip()
        if not block_id:
            raise ManifestError(f"{path}: block {position} has no id")
        blocks.append(
            ManifestBlock(
                id=block_id,
                index=_as_int(entry.get("index"), position),
                kind=str(entry.get("type") or "").strip(),
                content=str(entry.get("content") or ""),
                raw=str(entry.get("rawContent") or ""),
                page=_as_int(entry.get("page"), 0),
                heading_level=_heading_level(entry.get("headingLevel")),
                no_audio=bool(entry.get("noAudio", False)),
            )
        )

    seen: set[str] = set()
    for block in blocks:
        if block.id in seen:
            raise ManifestError(f"{path}: duplicate block id {block.id}")
        seen.add(block.id)

    blocks.sort(key=lambda block: block.index)
    return Manifest(
        path=path,
        base_id=str(payload.get("baseId") or ""),
        blocks=tuple(blocks),
    )


def text_for(block: ManifestBlock, text_source: str) -> str:
    """The manifest's text for the configured ``structure.text_source``."""
    if text_source == "raw":
        return block.raw or block.content
    return block.content or block.raw


def _heading_level(value: object) -> int | None:
    number = _as_int(value, 0)
    return number if 1 <= number <= 6 else None


def _as_int(value: object, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return int(value)
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default
