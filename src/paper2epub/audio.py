"""Audio plumbing: media-type sniffing, container duration probing, file store."""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Iterator
from dataclasses import dataclass

from .models import AudioClip

AUDIO_MAGIC: tuple[tuple[bytes, str], ...] = (
    (b"ID3", "audio/mpeg"),
    (b"OggS", "audio/ogg"),
    (b"RIFF", "audio/wav"),
    (b"fLaC", "audio/flac"),
)


def sniff_media_type(data: bytes, declared: str = "") -> str:
    """Best-effort media type, preferring a declared ``audio/*`` value."""
    if declared.startswith("audio/"):
        return declared
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "audio/mp4"
    for magic, media_type in AUDIO_MAGIC:
        if data.startswith(magic):
            return media_type
    if len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0:
        return "audio/mpeg"
    return declared or "application/octet-stream"


def _iter_boxes(data: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    offset = start
    while offset + 8 <= end:
        size, kind = struct.unpack(">I4s", data[offset : offset + 8])
        header = 8
        if size == 1:
            if offset + 16 > end:
                return
            (size,) = struct.unpack(">Q", data[offset + 8 : offset + 16])
            header = 16
        elif size == 0:
            size = end - offset
        if size < header or offset + size > end:
            return
        yield kind, offset + header, offset + size
        offset += size


def _find_box(data: bytes, kind: bytes, start: int, end: int) -> tuple[int, int] | None:
    for box_kind, payload_start, box_end in _iter_boxes(data, start, end):
        if box_kind == kind:
            return payload_start, box_end
    return None


def _header_duration(data: bytes, payload_start: int, box_end: int, version: int) -> float | None:
    if version == 0:
        if payload_start + 20 > box_end:
            return None
        timescale, duration = struct.unpack(">II", data[payload_start + 12 : payload_start + 20])
    else:
        if payload_start + 32 > box_end:
            return None
        timescale = struct.unpack(">I", data[payload_start + 20 : payload_start + 24])[0]
        duration = struct.unpack(">Q", data[payload_start + 24 : payload_start + 32])[0]
    if not timescale:
        return None
    seconds = duration / timescale
    return seconds if seconds > 0 else None


def probe_duration(data: bytes) -> float | None:
    """Read the duration (seconds) from an MP4/M4A container without ffmpeg.

    Prefers the movie header (``mvhd``) and falls back to the first track's
    media header (``mdhd``), which stays meaningful for fragmented files.
    """
    try:
        moov = _find_box(data, b"moov", 0, len(data))
        if moov is None:
            return None
        moov_start, moov_end = moov
        mvhd = _find_box(data, b"mvhd", moov_start, moov_end)
        if mvhd is not None:
            seconds = _header_duration(data, mvhd[0], mvhd[1], data[mvhd[0]])
            if seconds:
                return seconds
        for kind, payload_start, box_end in _iter_boxes(data, moov_start, moov_end):
            if kind != b"trak":
                continue
            mdia = _find_box(data, b"mdia", payload_start, box_end)
            if mdia is None:
                continue
            mdhd = _find_box(data, b"mdhd", mdia[0], mdia[1])
            if mdhd is not None:
                seconds = _header_duration(data, mdhd[0], mdhd[1], data[mdhd[0]])
                if seconds:
                    return seconds
    except (struct.error, IndexError):
        return None
    return None


def clip_filename(
    digest: str, media_type: str, extensions: dict[str, str] | None = None
) -> str:
    """Content-addressed file name for a clip."""
    return f"{digest[:16]}{(extensions or {}).get(media_type) or '.bin'}"


@dataclass(frozen=True, slots=True)
class AudioAsset:
    filename: str
    href: str
    media_type: str
    data: bytes
    duration: float
    digest: str = ""


class AudioStore:
    """Content-addressed collection of audio files for the EPUB."""

    def __init__(
        self, directory: str = "audio", *, extensions: dict[str, str] | None = None
    ) -> None:
        self.directory = directory.strip("/") or "audio"
        self.extensions = dict(extensions or {})
        self._assets: dict[str, AudioAsset] = {}

    def add(self, clip: AudioClip) -> AudioAsset:
        """Store a clip once, keyed by its content hash."""
        digest = hashlib.sha256(clip.data).hexdigest()
        if digest in self._assets:
            return self._assets[digest]

        media_type = sniff_media_type(clip.data, clip.media_type)
        filename = clip_filename(digest, media_type, self.extensions)
        asset = AudioAsset(
            filename=filename,
            href=f"{self.directory}/{filename}",
            media_type=media_type,
            data=clip.data,
            duration=clip.duration or probe_duration(clip.data) or 0.0,
            digest=digest,
        )
        self._assets[digest] = asset
        return asset

    @property
    def assets(self) -> list[AudioAsset]:
        return sorted(self._assets.values(), key=lambda asset: asset.href)
