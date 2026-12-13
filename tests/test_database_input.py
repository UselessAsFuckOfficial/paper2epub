import json
import os
import sqlite3
import zipfile

import pytest

from paper2epub.cli import main
from paper2epub.config import load_config
from paper2epub.ingest import IngestError, load_blocks
from paper2epub.pipeline import Pipeline

SCHEMA = """
CREATE TABLE items (
    id TEXT PRIMARY KEY,
    item_index INTEGER,
    type TEXT,
    content TEXT,
    page INTEGER,
    heading_level INTEGER,
    visual_content TEXT,
    extracted_caption TEXT,
    status TEXT,
    audio_base64 TEXT,
    content_type TEXT,
    start_time REAL,
    item_duration REAL,
    audio_issues TEXT,
    word_timestamps_new TEXT,
    cache_hit INTEGER,
    coalesced INTEGER
)
"""


def write_database(path, responses):
    """Rebuild the sample responses as an ``items`` table."""
    connection = sqlite3.connect(path)
    connection.executescript(SCHEMA)
    rows = []
    for index, file in enumerate(sorted(responses.glob("response_*.json"))):
        payload = json.loads(file.read_text(encoding="utf-8"))
        meta = payload["metadata"]
        rows.append(
            (
                payload["blockId"],
                meta.get("index", index),
                meta.get("type"),
                meta.get("rawContent"),
                meta.get("page", 1),
                meta.get("headingLevel"),
                None,
                None,
                payload.get("status"),
                payload.get("audio_base64"),
                payload.get("contentType"),
                meta.get("startTime"),
                meta.get("itemDuration"),
                json.dumps(meta.get("audioIssues", [])),
                json.dumps(meta.get("wordTimestampsNew", [])),
                0,
                0,
            )
        )
    connection.executemany(
        "INSERT INTO items VALUES (" + ", ".join("?" * 17) + ")", rows
    )
    connection.commit()
    connection.close()
    return path


@pytest.fixture
def database(root, tmp_path):
    return write_database(tmp_path / "library.db", root / "responses")


@pytest.fixture
def local(root, tmp_path, database):
    return load_config(
        root / "config" / "sample.epub.toml",
        overrides=[
            f"input.database={json.dumps(str(database))}",
            f"packaging.output={json.dumps(str(tmp_path / 'book.epub'))}",
            "logging.enabled=false",
        ],
    )


def test_items_are_read_like_responses(root, local):
    from_db = load_blocks(local)
    from_files = load_blocks(
        load_config(
            root / "config" / "sample.epub.toml",
            overrides=["logging.enabled=false"],
        )
    )

    assert [block.id for block in from_db.blocks] == [
        block.id for block in from_files.blocks
    ]
    assert [block.text for block in from_db.blocks] == [
        block.text for block in from_files.blocks
    ]
    assert [block.words for block in from_db.blocks] == [
        block.words for block in from_files.blocks
    ]
    assert [block.audio.duration for block in from_db.blocks if block.audio] == [
        block.audio.duration for block in from_files.blocks if block.audio
    ]


def test_database_input_builds_the_same_book(root, tmp_path, local):
    result = Pipeline(local).run()

    files_config = load_config(
        root / "config" / "sample.epub.toml",
        overrides=[
            f"packaging.output={json.dumps(str(tmp_path / 'files.epub'))}",
            "logging.enabled=false",
        ],
    )
    reference = Pipeline(files_config).run()

    assert result.output.read_bytes() == reference.output.read_bytes()
    with zipfile.ZipFile(result.output) as archive:
        assert archive.read("OEBPS/overlays/chapter-0001.smil")


def test_items_with_another_status_are_skipped(local, database):
    connection = sqlite3.connect(database)
    connection.execute("UPDATE items SET status = 'failed' WHERE item_index = 1")
    connection.commit()
    connection.close()

    report = load_blocks(local)
    assert len(report.blocks) == 2
    assert any("status is not 'completed'" in warning for warning in report.warnings)


def test_broken_word_timings_are_reported(local, database):
    connection = sqlite3.connect(database)
    connection.execute("UPDATE items SET word_timestamps_new = 'not json'")
    connection.commit()
    connection.close()

    report = load_blocks(local)
    assert all(not block.words for block in report.blocks)
    assert any("word timings" in warning for warning in report.warnings)


def test_missing_table_is_reported(tmp_path, root):
    path = tmp_path / "empty.db"
    sqlite3.connect(path).close()
    config = load_config(
        root / "config" / "sample.epub.toml",
        overrides=[f"input.database={json.dumps(str(path))}", "logging.enabled=false"],
    )

    with pytest.raises(IngestError, match="no 'items' table"):
        load_blocks(config)


def test_missing_columns_are_reported(tmp_path, root):
    path = tmp_path / "partial.db"
    connection = sqlite3.connect(path)
    connection.executescript("CREATE TABLE items (id TEXT PRIMARY KEY, content TEXT)")
    connection.commit()
    connection.close()
    config = load_config(
        root / "config" / "sample.epub.toml",
        overrides=[f"input.database={json.dumps(str(path))}", "logging.enabled=false"],
    )

    with pytest.raises(IngestError, match="missing column"):
        load_blocks(config)


def test_editing_the_database_marks_ingest_stale(local, database):
    pipeline = Pipeline(local)
    pipeline.run()
    assert pipeline.status()[0].state == "done"

    stat = database.stat()
    os.utime(database, ns=(stat.st_atime_ns, stat.st_mtime_ns + 1_000_000))
    assert pipeline.status()[0].state == "stale"


def test_cli_accepts_a_database(root, tmp_path, database, capsys):
    assert (
        main(
            [
                "build",
                "-c",
                str(root / "config" / "sample.epub.toml"),
                "--database",
                str(database),
                "-o",
                str(tmp_path / "cli.epub"),
                "--no-log",
            ]
        )
        == 0
    )
    assert (tmp_path / "cli.epub").is_file()
    assert "3 blocks" in capsys.readouterr().out
