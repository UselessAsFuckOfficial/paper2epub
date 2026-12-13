"""Reading ``responses/response_*.json`` into an ordered list of blocks."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from . import manifest as manifests
from .audio import probe_duration
from .config import EpubConfig
from .log import get_logger
from .models import Block, BlockError, parse_block

log = get_logger("ingest")


class IngestError(RuntimeError):
    """Raised when the response directory cannot be turned into a book."""


@dataclass(slots=True)
class LoadReport:
    blocks: list[Block]
    warnings: list[str]
    files: int


ITEM_COLUMNS = (
    "id",
    "item_index",
    "type",
    "content",
    "page",
    "heading_level",
    "status",
    "audio_base64",
    "content_type",
    "start_time",
    "item_duration",
    "word_timestamps_new",
)


def load_blocks(config: EpubConfig) -> LoadReport:
    """Read the book's blocks from ``input.database`` or the response files."""
    database = config.input.database.strip()
    if database:
        return _load_from_database(Path(database).expanduser(), config)
    return _load_from_files(config)


def _load_from_database(path: Path, config: EpubConfig) -> LoadReport:
    if not path.is_file():
        raise IngestError(f"input database not found: {path}")

    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise IngestError(f"{path}: cannot open database ({exc})") from exc
    try:
        columns = {
            str(row[1]) for row in connection.execute("PRAGMA table_info(items)")
        }
        if not columns:
            raise IngestError(f"{path}: no 'items' table")
        missing = [name for name in ITEM_COLUMNS if name not in columns]
        if missing:
            raise IngestError(
                f"{path}: items table is missing column(s): {', '.join(missing)}"
            )
        rows = connection.execute(
            f"SELECT {', '.join(ITEM_COLUMNS)} FROM items ORDER BY page, item_index"
        ).fetchall()
    except sqlite3.Error as exc:
        raise IngestError(f"{path}: cannot read items ({exc})") from exc
    finally:
        connection.close()

    log.info("reading %d item(s) from %s", len(rows), path)

    warnings: list[str] = []
    blocks: list[Block] = []
    seen: set[str] = set()

    for row in rows:
        record = dict(zip(ITEM_COLUMNS, row, strict=True))
        block_id = str(record["id"] or "").strip()
        if not block_id:
            warnings.append(f"{path.name}: skipped item without an id")
            continue
        if block_id in seen:
            warnings.append(f"{path.name}: skipped duplicate id {block_id}")
            continue
        seen.add(block_id)

        try:
            block = parse_block(
                _item_payload(record, path.name, warnings),
                source=f"{path.name}:{block_id}",
                text_source=config.structure.text_source,
            )
        except BlockError as exc:
            raise IngestError(str(exc)) from exc

        if block is None:
            warnings.append(
                f"{path.name}: {block_id} skipped (status is not 'completed')"
            )
            continue
        blocks.append(_resolve_duration(block, config, warnings))

    if not blocks:
        raise IngestError(f"{path}: no usable items found")

    blocks.sort(key=lambda block: (block.page, block.order))
    log.info(
        "blocks: %d usable from %d item(s), %d warning(s)",
        len(blocks),
        len(rows),
        len(warnings),
    )
    return LoadReport(blocks=blocks, warnings=warnings, files=len(rows))


def _item_payload(
    record: dict[str, object], source: str, warnings: list[str]
) -> dict[str, object]:
    """Shape an ``items`` row like a response file, so parsing is shared."""
    block_id = str(record["id"])
    return {
        "status": record["status"],
        "blockId": block_id,
        "audio_base64": record["audio_base64"],
        "metadata": {
            "blockId": block_id,
            "index": record["item_index"],
            "type": record["type"],
            "rawContent": record["content"],
            "content": record["content"],
            "page": record["page"],
            "headingLevel": record["heading_level"],
            "startTime": record["start_time"],
            "itemDuration": record["item_duration"],
            "contentType": record["content_type"],
            "wordTimestampsNew": _json_list(
                record["word_timestamps_new"], f"{source}:{block_id}", warnings
            ),
        },
    }


def _json_list(raw: object, source: str, warnings: list[str]) -> list:
    if raw is None or raw == "":
        return []
    if isinstance(raw, list):
        return raw
    try:
        value = json.loads(str(raw))
    except json.JSONDecodeError:
        warnings.append(f"{source}: word timings are not valid JSON, ignored")
        return []
    return value if isinstance(value, list) else []


def _load_from_files(config: EpubConfig) -> LoadReport:
    directory = Path(config.input.directory)
    if not directory.is_dir():
        raise IngestError(f"response directory not found: {directory}")

    paths = sorted(path for path in directory.glob(config.input.pattern) if path.is_file())
    if not paths:
        raise IngestError(
            f"no files matching {config.input.pattern!r} in {directory}"
        )

    log.info("reading %d file(s) from %s", len(paths), directory)

    warnings: list[str] = []
    blocks: list[Block] = []
    seen: dict[str, str] = {}

    for path in paths:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise IngestError(f"{path}: cannot read response ({exc})") from exc
        if not isinstance(payload, dict):
            raise IngestError(f"{path}: expected a single JSON object")

        try:
            block = parse_block(
                payload, source=path.name, text_source=config.structure.text_source
            )
        except BlockError as exc:
            raise IngestError(str(exc)) from exc

        if block is None:
            warnings.append(f"{path.name}: skipped (status is not 'completed')")
            log.warning("%s: skipped, status is not 'completed'", path.name)
            continue
        if block.id in seen:
            warnings.append(
                f"{path.name}: skipped duplicate blockId {block.id} "
                f"(already seen in {seen[block.id]})"
            )
            log.warning("%s: duplicate blockId %s", path.name, block.id)
            continue
        seen[block.id] = path.name
        log.debug("%s: %s %r", path.name, block.kind, block.text[:60])
        blocks.append(_resolve_duration(block, config, warnings))

    if not blocks:
        raise IngestError(f"{directory}: no usable blocks found")

    try:
        path = manifests.resolve(config)
        index = manifests.load(path) if path is not None else None
    except manifests.ManifestError as exc:
        raise IngestError(str(exc)) from exc

    if index is None:
        blocks.sort(key=lambda block: (block.page, block.order))
    else:
        blocks = _apply_manifest(blocks, index, config, warnings)
        log.info("manifest: %d block(s) from %s", len(index.blocks), index.path)
    log.info(
        "blocks: %d usable from %d file(s), %d warning(s)",
        len(blocks),
        len(paths),
        len(warnings),
    )
    return LoadReport(blocks=blocks, warnings=warnings, files=len(paths))


def _resolve_duration(block: Block, config: EpubConfig, warnings: list[str]) -> Block:
    clip = block.audio
    if clip is None:
        return block

    source = config.audio.duration_source
    probed = probe_duration(clip.data) if source in {"auto", "container"} else None
    if probed is None and source == "container":
        warnings.append(
            f"{block.source}: container duration unavailable, falling back to itemDuration"
        )
    duration = probed if probed is not None else (clip.duration or 0.0)
    if duration <= 0:
        warnings.append(
            f"{block.source}: no usable audio duration, block {block.id} is not narrated"
        )
        duration = 0.0
    return replace(block, audio=clip.with_duration(duration or None))


def _apply_manifest(
    blocks: list[Block],
    index: manifests.Manifest,
    config: EpubConfig,
    warnings: list[str],
) -> list[Block]:
    """Order blocks by the manifest and fill in what it knows."""
    remaining = {block.id: block for block in blocks}
    ordered: list[Block] = []

    for entry in index.blocks:
        block = remaining.pop(entry.id, None)
        if block is None:
            warnings.append(
                f"{index.path.name}: block {entry.id} has no response, rendered without audio"
            )
            ordered.append(_from_manifest(entry, config))
            continue
        ordered.append(_merge(entry, block, config))

    for block in sorted(remaining.values(), key=lambda item: (item.page, item.order)):
        warnings.append(
            f"{block.source}: block {block.id} is missing from the manifest, "
            f"appended at the end"
        )
        ordered.append(block)
    return ordered


def _merge(entry: manifests.ManifestBlock, block: Block, config: EpubConfig) -> Block:
    text = block.text
    if config.structure.text_source != "transcript":
        text = manifests.text_for(entry, config.structure.text_source) or block.text
    return replace(
        block,
        kind=entry.kind or block.kind,
        text=text,
        page=entry.page or block.page,
        order=entry.index,
        heading_level=(
            entry.heading_level
            if entry.heading_level is not None
            else block.heading_level
        ),
        audio=None if entry.no_audio else block.audio,
    )


def _from_manifest(entry: manifests.ManifestBlock, config: EpubConfig) -> Block:
    return Block(
        id=entry.id,
        kind=entry.kind,
        text=manifests.text_for(entry, config.structure.text_source),
        transcript="",
        page=entry.page,
        order=entry.index,
        start=0.0,
        duration=0.0,
        words=(),
        heading_level=entry.heading_level,
        audio=None,
        source="manifest.json",
    )
