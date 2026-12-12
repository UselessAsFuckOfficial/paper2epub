import json
import shutil
import zipfile

import pytest

from paper2epub.config import load_config
from paper2epub.ingest import IngestError, load_blocks
from paper2epub.pipeline import Pipeline


@pytest.fixture
def local(root, tmp_path):
    responses = tmp_path / "responses"
    shutil.copytree(root / "responses", responses)
    return load_config(
        root / "config" / "sample.epub.toml",
        overrides=[
            f"input.directory={json.dumps(str(responses))}",
            f"packaging.output={json.dumps(str(tmp_path / 'book.epub'))}",
            "logging.enabled=false",
        ],
    )


def write_manifest(config, blocks, **extra):
    path = config.input.directory + "/manifest.json"
    payload = {"schemaVersion": 1, "baseId": "sample", "blocks": blocks, **extra}
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    return path


def entry(block_id, index, kind="text", content="", raw=None, page=1, **extra):
    return {
        "id": block_id,
        "index": index,
        "type": kind,
        "content": content,
        "rawContent": content if raw is None else raw,
        "page": page,
        "noAudio": False,
        **extra,
    }


def test_manifest_orders_blocks_and_supplies_text(local):
    write_manifest(
        local,
        [
            entry("bbb4ed55c9c1d7c3f65dbb5f", 0, "text", "by Thomas Gifford"),
            entry(
                "6023575e98b192550c2dacf3",
                1,
                "main_title",
                "The Assassini",
                raw="THE ASSASSINI",
                headingLevel=1,
            ),
        ],
    )

    report = load_blocks(local)
    assert [block.id for block in report.blocks][:2] == [
        "bbb4ed55c9c1d7c3f65dbb5f",
        "6023575e98b192550c2dacf3",
    ]
    title = report.blocks[1]
    assert title.kind == "main_title"
    assert title.text == "THE ASSASSINI"  # default text_source is "raw"
    assert title.heading_level == 1

    local.structure.text_source = "content"
    assert load_blocks(local).blocks[1].text == "The Assassini"


def test_manifest_block_without_response_is_rendered_without_audio(local):
    write_manifest(
        local,
        [
            entry("6023575e98b192550c2dacf3", 0, "main_title", "The Assassini", headingLevel=1),
            entry("4c83bd5bb3ecf20def78b77e", 1, "text", "Dedication"),
        ],
    )

    report = load_blocks(local)
    added = next(block for block in report.blocks if block.id == "4c83bd5bb3ecf20def78b77e")
    assert added.text == "Dedication"
    assert added.audio is None
    assert any("no response" in warning for warning in report.warnings)

    result = Pipeline(local).run()
    with zipfile.ZipFile(result.output) as archive:
        page = archive.read("OEBPS/text/chapter-0001.xhtml").decode("utf-8")
    assert "Dedication" in page


def test_no_audio_flag_drops_the_clip(local):
    write_manifest(
        local,
        [
            entry(
                "6023575e98b192550c2dacf3",
                0,
                "main_title",
                "The Assassini",
                headingLevel=1,
                noAudio=True,
            )
        ],
    )

    report = load_blocks(local)
    title = report.blocks[0]
    assert title.audio is None
    assert Pipeline(local).run().audio_files == 1  # only the author clip remains


def test_responses_missing_from_the_manifest_are_kept(local):
    write_manifest(local, [entry("6023575e98b192550c2dacf3", 0, "main_title", "The Assassini")])

    report = load_blocks(local)
    assert len(report.blocks) == 3
    assert report.blocks[0].id == "6023575e98b192550c2dacf3"
    assert any("missing from the manifest" in warning for warning in report.warnings)


def test_manifest_can_be_disabled(local):
    write_manifest(local, [entry("6023575e98b192550c2dacf3", 0, "main_title", "Ignored")])

    local.input.manifest = "none"
    report = load_blocks(local)
    assert len(report.blocks) == 3
    assert report.blocks[0].text != "Ignored"


@pytest.mark.parametrize(
    "payload",
    [
        {"schemaVersion": 99, "blocks": [{"id": "a"}]},
        {"schemaVersion": 1, "blocks": []},
        {"schemaVersion": 1, "blocks": [{"index": 0}]},
        {"schemaVersion": 1, "blocks": [{"id": "a"}, {"id": "a"}]},
    ],
)
def test_invalid_manifests_are_rejected(local, payload):
    path = local.input.directory + "/manifest.json"
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)

    with pytest.raises(IngestError):
        load_blocks(local)


def test_editing_the_manifest_triggers_ingest(local):
    pipeline = Pipeline(local)
    pipeline.run()
    assert pipeline.status()[0].state == "done"

    write_manifest(local, [entry("6023575e98b192550c2dacf3", 0, "main_title", "Renamed")])
    assert pipeline.status()[0].state == "stale"
