"""Data model for a Paper2Audio response file and the derived publication."""

from __future__ import annotations

import base64
import binascii
import hashlib
import math
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any


class BlockError(ValueError):
    """Raised when a response file cannot be turned into a block."""


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return number if math.isfinite(number) else default


def _as_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_str(value: Any) -> str:
    return value if isinstance(value, str) else ""


@dataclass(frozen=True, slots=True)
class Word:
    """A single spoken token and its offsets inside its own audio clip."""

    text: str
    trailing: str
    start: float
    end: float


@dataclass(frozen=True, slots=True)
class AudioClip:
    data: bytes
    media_type: str
    duration: float | None = None
    sha256: str = ""

    def with_duration(self, duration: float | None) -> AudioClip:
        return replace(self, duration=duration)


@dataclass(frozen=True, slots=True)
class Block:
    """One narration unit: text plus the audio that speaks it."""

    id: str
    kind: str
    text: str
    transcript: str
    page: int
    order: int
    start: float
    duration: float
    words: tuple[Word, ...] = ()
    heading_level: int | None = None
    audio: AudioClip | None = None
    source: str = ""

    @property
    def is_empty(self) -> bool:
        return not self.text.strip()


def _decode_audio(value: str, source: str, media_type: str = "") -> AudioClip | None:
    if not value:
        return None
    try:
        payload = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise BlockError(f"{source}: audio_base64 is not valid base64 ({exc})") from exc
    if not payload:
        return None
    return AudioClip(data=payload, media_type=media_type)


def _parse_words(raw: Any, source: str) -> tuple[Word, ...]:
    if not isinstance(raw, list):
        return ()
    words: list[Word] = []
    for entry in raw:
        if not isinstance(entry, Mapping):
            continue
        text = _as_str(entry.get("text"))
        if not text:
            continue
        start = max(0.0, _as_float(entry.get("start_ts", entry.get("start"))))
        end = _as_float(entry.get("end_ts", entry.get("end")), start)
        words.append(
            Word(
                text=text,
                trailing=_as_str(entry.get("whitespace")),
                start=start,
                end=max(start, end),
            )
        )
    return tuple(words)


def parse_block(
    data: Mapping[str, Any],
    *,
    source: str = "",
    text_source: str = "raw",
) -> Block | None:
    """Build a :class:`Block` from one decoded response file.

    Returns ``None`` for responses that are not completed, so callers can report
    them and move on.
    """
    status = _as_str(data.get("status")).lower()
    if status and status != "completed":
        return None

    meta = data.get("metadata")
    meta = dict(meta) if isinstance(meta, Mapping) else {}
    merged: dict[str, Any] = {**data, **meta}

    transcript = _as_str(merged.get("transcript"))
    raw_text = _as_str(merged.get("rawContent"))
    text = raw_text if text_source == "raw" else transcript
    if not text:
        text = raw_text or transcript

    block_id = _as_str(data.get("blockId")) or _as_str(meta.get("blockId"))
    if not block_id:
        digest = hashlib.sha1(
            repr(sorted(merged.items())).encode("utf-8", "replace")
        ).hexdigest()
        block_id = f"auto{digest[:20]}"

    heading_level = _as_int(merged.get("headingLevel"), 0)
    if not 1 <= heading_level <= 6:
        heading_level = 0

    audio = _decode_audio(
        _as_str(data.get("audio_base64") or merged.get("audio_base64")),
        source,
        _as_str(merged.get("contentType")),
    )
    if audio is not None:
        audio = audio.with_duration(
            _as_float(merged.get("itemDuration"), 0.0) or None
        )

    words = _parse_words(
        merged.get("wordTimestampsNew") or merged.get("wordTimestamps"), source
    )

    return Block(
        id=block_id,
        kind=_as_str(merged.get("type")) or "paragraph",
        text=text,
        transcript=transcript,
        page=_as_int(merged.get("page")),
        order=_as_int(merged.get("index")),
        start=max(0.0, _as_float(merged.get("startTime"))),
        duration=max(0.0, _as_float(merged.get("itemDuration"))),
        words=words,
        heading_level=heading_level or None,
        audio=audio,
        source=source,
    )


@dataclass(frozen=True, slots=True)
class Publication:
    """Resolved Dublin Core metadata for the package document."""

    title: str
    language: str
    identifier: str
    authors: tuple[str, ...] = ()
    publisher: str = ""
    description: str = ""
    subjects: tuple[str, ...] = ()
    rights: str = ""
    date: str = ""
    modified: str = ""
    series: str = ""
    series_index: float | None = None
    subtitle: str = ""
