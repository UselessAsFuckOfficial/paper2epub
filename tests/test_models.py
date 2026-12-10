import json

import pytest

from paper2epub.models import parse_block


@pytest.fixture
def payload(responses):
    return json.loads((responses / "response_0000.json").read_text(encoding="utf-8"))


def test_parses_a_complete_response(payload):
    block = parse_block(payload, source="response_0000.json")
    assert block.id == "6023575e98b192550c2dacf3"
    assert block.kind == "main_title"
    assert block.text == "The Assassini"
    assert block.page == 1
    assert block.order == 0
    assert block.heading_level == 1
    assert [word.text for word in block.words] == ["The", "Assassini"]
    assert block.audio is not None
    assert block.audio.data[4:8] == b"ftyp"
    assert block.audio.duration == pytest.approx(1.625)


def test_heading_sentinel_is_not_a_heading(responses):
    payload = json.loads((responses / "response_0002.json").read_text(encoding="utf-8"))
    block = parse_block(payload)
    assert block.kind == "watermark"
    assert block.heading_level is None


def test_unfinished_response_is_skipped(payload):
    assert parse_block({**payload, "status": "failed"}) is None


def test_text_source_can_prefer_transcript(payload):
    payload = {**payload, "metadata": {**payload["metadata"], "rawContent": "raw"}}
    assert parse_block(payload, text_source="raw").text == "raw"
    assert parse_block(payload, text_source="transcript").text == "The Assassini"


def test_missing_block_id_is_derived(payload):
    payload = {**payload}
    payload.pop("blockId")
    payload["metadata"] = {k: v for k, v in payload["metadata"].items() if k != "blockId"}
    first = parse_block(payload)
    assert first.id.startswith("auto")
    assert first.id == parse_block(payload).id


def test_invalid_base64_raises(payload):
    from paper2epub.models import BlockError

    with pytest.raises(BlockError, match="not valid base64"):
        parse_block({**payload, "audio_base64": "!!!!"})


def test_word_timestamps_are_sanitised(payload):
    payload = {
        **payload,
        "metadata": {
            **payload["metadata"],
            "wordTimestampsNew": [
                {"text": "A", "start_ts": 1.0, "end_ts": 0.5},
                {"text": "", "start_ts": 0.0, "end_ts": 1.0},
                {"text": "B", "start_ts": -3, "end_ts": "x"},
            ],
        },
    }
    words = parse_block(payload).words
    assert [word.text for word in words] == ["A", "B"]
    assert words[0].end >= words[0].start
    assert words[1].start == 0.0
    assert words[1].end == 0.0
