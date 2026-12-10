"""Reading ``responses/response_*.json`` into an ordered list of blocks."""

from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path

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


def load_blocks(config: EpubConfig) -> LoadReport:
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

    blocks.sort(key=lambda block: (block.page, block.order))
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
