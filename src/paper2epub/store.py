"""SQLite storage for the ingested blocks and their audio.

The response files are parsed once and their data - text, word timings and the
clip bytes themselves - lands in one database instead of a directory of JSON and
audio files. Clips are keyed by content hash, so identical audio is stored once,
and the packaging step reads the bytes straight back out of the database.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Mapping, Sequence
from pathlib import Path

from .audio import AudioAsset
from .models import AudioClip, Block, Word

SCHEMA_VERSION = 1

SCHEMA = """
CREATE TABLE blocks (
    id TEXT PRIMARY KEY,
    ordinal INTEGER NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    transcript TEXT NOT NULL,
    page INTEGER NOT NULL,
    block_order INTEGER NOT NULL,
    start REAL NOT NULL,
    duration REAL NOT NULL,
    heading_level INTEGER,
    source TEXT NOT NULL,
    words TEXT NOT NULL,
    audio_sha256 TEXT,
    audio_media_type TEXT NOT NULL DEFAULT '',
    audio_duration REAL NOT NULL DEFAULT 0
);
CREATE INDEX blocks_ordinal ON blocks (ordinal);

CREATE TABLE clips (
    sha256 TEXT PRIMARY KEY,
    media_type TEXT NOT NULL,
    duration REAL NOT NULL,
    size INTEGER NOT NULL,
    bytes BLOB NOT NULL
);

CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

BLOCK_COLUMNS = (
    "id",
    "ordinal",
    "kind",
    "text",
    "transcript",
    "page",
    "block_order",
    "start",
    "duration",
    "heading_level",
    "source",
    "words",
    "audio_sha256",
    "audio_media_type",
    "audio_duration",
)


class BlockStore:
    """A per-book SQLite file holding blocks and their clips."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    # -- writing ------------------------------------------------------------

    def write(
        self,
        blocks: Sequence[Block],
        clips: Mapping[str, AudioAsset],
        *,
        source: str = "",
    ) -> None:
        """Replace the whole store, atomically, from one ingest pass."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_name(self.path.name + ".tmp")
        temporary.unlink(missing_ok=True)
        connection = sqlite3.connect(temporary)
        try:
            connection.executescript(SCHEMA)
            connection.executemany(
                "INSERT INTO clips (sha256, media_type, duration, size, bytes)"
                " VALUES (?, ?, ?, ?, ?)",
                [
                    (digest, asset.media_type, asset.duration, len(asset.data), asset.data)
                    for digest, asset in clips.items()
                ],
            )
            connection.executemany(
                f"INSERT INTO blocks ({', '.join(BLOCK_COLUMNS)})"
                f" VALUES ({', '.join('?' * len(BLOCK_COLUMNS))})",
                [self._row(ordinal, block) for ordinal, block in enumerate(blocks)],
            )
            connection.executemany(
                "INSERT INTO meta (key, value) VALUES (?, ?)",
                [
                    ("schema_version", str(SCHEMA_VERSION)),
                    ("source", source),
                    ("blocks", str(len(blocks))),
                ],
            )
            connection.commit()
        finally:
            connection.close()
        os.replace(temporary, self.path)

    @staticmethod
    def _row(ordinal: int, block: Block) -> tuple[object, ...]:
        clip = block.audio
        return (
            block.id,
            ordinal,
            block.kind,
            block.text,
            block.transcript,
            block.page,
            block.order,
            block.start,
            block.duration,
            block.heading_level,
            block.source,
            json.dumps(
                [
                    {
                        "text": word.text,
                        "trailing": word.trailing,
                        "start": word.start,
                        "end": word.end,
                    }
                    for word in block.words
                ],
                ensure_ascii=False,
            ),
            clip.sha256 if clip else None,
            clip.media_type if clip else "",
            clip.duration or 0.0 if clip else 0.0,
        )

    # -- reading ------------------------------------------------------------

    def blocks(self) -> list[Block]:
        """Every block in book order, with clip metadata but no clip bytes."""
        with sqlite3.connect(self.path) as connection:
            rows = connection.execute(
                f"SELECT {', '.join(BLOCK_COLUMNS)} FROM blocks ORDER BY ordinal"
            ).fetchall()
        return [self._block(row) for row in rows]

    @staticmethod
    def _block(row: Sequence[object]) -> Block:
        (
            block_id,
            _ordinal,
            kind,
            text,
            transcript,
            page,
            block_order,
            start,
            duration,
            heading_level,
            source,
            words,
            audio_sha256,
            audio_media_type,
            audio_duration,
        ) = row
        clip = None
        if audio_sha256:
            clip = AudioClip(
                data=b"",
                media_type=str(audio_media_type),
                duration=float(audio_duration or 0.0),
                sha256=str(audio_sha256),
            )
        return Block(
            id=str(block_id),
            kind=str(kind),
            text=str(text),
            transcript=str(transcript),
            page=int(page),
            order=int(block_order),
            start=float(start),
            duration=float(duration),
            words=tuple(
                Word(
                    text=entry["text"],
                    trailing=entry["trailing"],
                    start=float(entry["start"]),
                    end=float(entry["end"]),
                )
                for entry in json.loads(str(words))
            ),
            heading_level=None if heading_level is None else int(heading_level),
            audio=clip,
            source=str(source),
        )

    def rows(self, columns: Sequence[str]) -> list[tuple]:
        """Selected columns in book order, for fingerprinting."""
        unknown = [name for name in columns if name not in BLOCK_COLUMNS]
        if unknown:
            raise ValueError(f"unknown block columns: {', '.join(unknown)}")
        with sqlite3.connect(self.path) as connection:
            return connection.execute(
                f"SELECT {', '.join(columns)} FROM blocks ORDER BY ordinal"
            ).fetchall()

    def clip_bytes(self, sha256: str) -> bytes | None:
        with sqlite3.connect(self.path) as connection:
            row = connection.execute(
                "SELECT bytes FROM clips WHERE sha256 = ?", (sha256,)
            ).fetchone()
        return None if row is None else bytes(row[0])

    def clips(self) -> list[tuple[str, str, float, int]]:
        """``(sha256, media_type, duration, size)`` for every stored clip."""
        with sqlite3.connect(self.path) as connection:
            return connection.execute(
                "SELECT sha256, media_type, duration, size FROM clips ORDER BY sha256"
            ).fetchall()

    def summary(self) -> dict[str, int]:
        with sqlite3.connect(self.path) as connection:
            blocks = connection.execute("SELECT COUNT(*) FROM blocks").fetchone()[0]
            clips, size = connection.execute(
                "SELECT COUNT(*), COALESCE(SUM(size), 0) FROM clips"
            ).fetchone()
        return {"blocks": int(blocks), "clips": int(clips), "bytes": int(size)}
