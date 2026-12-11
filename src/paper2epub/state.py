"""On-disk checkpoints: step records, input fingerprints, artifact (de)serialisation.

Every pipeline step records the hash of its inputs and the list of files it
produced. A later run compares the recorded hash with the current one, which is
what makes ``paper2epub status`` and resuming possible.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import AudioClip, Block, Word
from .structure import Document, Item, Role

STATE_VERSION = 1

STEPS: tuple[str, ...] = ("ingest", "structure", "audio", "markup", "overlays", "package")


# ---------------------------------------------------------------------------
# Artifacts
# ---------------------------------------------------------------------------


def block_to_dict(block: Block) -> dict[str, Any]:
    audio = None
    if block.audio is not None:
        audio = {
            "media_type": block.audio.media_type,
            "duration": block.audio.duration,
            "sha256": hashlib.sha256(block.audio.data).hexdigest(),
            "data": base64.b64encode(block.audio.data).decode("ascii"),
        }
    return {
        "id": block.id,
        "kind": block.kind,
        "text": block.text,
        "transcript": block.transcript,
        "page": block.page,
        "order": block.order,
        "start": block.start,
        "duration": block.duration,
        "heading_level": block.heading_level,
        "source": block.source,
        "words": [
            {
                "text": word.text,
                "trailing": word.trailing,
                "start": word.start,
                "end": word.end,
            }
            for word in block.words
        ],
        "audio": audio,
    }


def block_from_dict(data: Mapping[str, Any]) -> Block:
    audio_data = data.get("audio")
    audio = None
    if audio_data:
        audio = AudioClip(
            data=base64.b64decode(audio_data["data"]),
            media_type=audio_data.get("media_type", ""),
            duration=audio_data.get("duration"),
        )
    return Block(
        id=data["id"],
        kind=data.get("kind", ""),
        text=data.get("text", ""),
        transcript=data.get("transcript", ""),
        page=int(data.get("page", 0)),
        order=int(data.get("order", 0)),
        start=float(data.get("start", 0.0)),
        duration=float(data.get("duration", 0.0)),
        words=tuple(Word(**word) for word in data.get("words", ())),
        heading_level=data.get("heading_level"),
        audio=audio,
        source=data.get("source", ""),
    )


def document_to_dict(document: Document) -> dict[str, Any]:
    """Serialise a document by block id, so the text lives in one place only."""
    return {
        "number": document.number,
        "title": document.title,
        "section_type": document.section_type,
        "title_item": document.title_item.block.id if document.title_item else None,
        "items": [
            {"block": item.block.id, "tag": item.role.tag, "css": item.role.css_class}
            for item in document.items
        ],
    }


def document_from_dict(data: Mapping[str, Any], blocks: Mapping[str, Block]) -> Document:
    items = [
        Item(
            block=blocks[entry["block"]],
            role=Role(entry.get("tag", "p"), entry.get("css", "")),
        )
        for entry in data["items"]
    ]
    title_id = data.get("title_item")
    title_item = next((item for item in items if item.block.id == title_id), None)
    return Document(
        number=data["number"],
        title=data.get("title", ""),
        items=items,
        title_item=title_item,
        section_type=data.get("section_type", "chapter"),
    )


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(payload, indent=1, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    os.replace(temporary, path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def hash_tree(root: Path) -> str:
    """Fingerprint every file under ``root``, including relative paths."""
    digest = hashlib.sha256()
    if not root.exists():
        return ""
    for path in sorted(item for item in root.rglob("*") if item.is_file()):
        digest.update(path.relative_to(root).as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(hash_file(path).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Step records
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class StepRecord:
    """What a finished (or failed) step left behind."""

    name: str
    input_hash: str = ""
    status: str = "done"
    duration: float = 0.0
    outputs: list[str] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "input_hash": self.input_hash,
            "duration": round(self.duration, 4),
            "outputs": self.outputs,
            "summary": self.summary,
            "error": self.error,
        }

    @classmethod
    def from_dict(cls, name: str, data: Mapping[str, Any]) -> StepRecord:
        return cls(
            name=name,
            input_hash=data.get("input_hash", ""),
            status=data.get("status", "done"),
            duration=float(data.get("duration", 0.0)),
            outputs=list(data.get("outputs", ())),
            summary=dict(data.get("summary", {})),
            error=data.get("error", ""),
        )


class StateFile:
    """``state.json``: the step records of one work directory."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, StepRecord]:
        if not self.path.is_file():
            return {}
        try:
            payload = read_json(self.path)
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(payload, dict) or payload.get("version") != STATE_VERSION:
            return {}
        steps = payload.get("steps")
        if not isinstance(steps, dict):
            return {}
        return {
            name: StepRecord.from_dict(name, data)
            for name, data in steps.items()
            if name in STEPS and isinstance(data, dict)
        }

    def save(self, steps: Mapping[str, StepRecord]) -> None:
        write_json(
            self.path,
            {
                "version": STATE_VERSION,
                "steps": {name: record.to_dict() for name, record in steps.items()},
            },
        )
