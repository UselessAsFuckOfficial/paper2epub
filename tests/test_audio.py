import base64
import json

import pytest

from paper2epub.audio import AudioStore, probe_duration, sniff_media_type
from paper2epub.models import AudioClip


def sample(responses, index):
    payload = json.loads((responses / f"response_{index:04d}.json").read_text("utf-8"))
    return base64.b64decode(payload["audio_base64"]), payload["metadata"]["itemDuration"]


@pytest.mark.parametrize("index", [0, 1, 2])
def test_probe_duration_matches_metadata(responses, index):
    data, expected = sample(responses, index)
    assert probe_duration(data) == pytest.approx(expected, abs=1e-6)


def test_probe_duration_returns_none_for_garbage():
    assert probe_duration(b"not an mp4 file at all") is None


def test_sniff_prefers_declared_audio_type():
    ftyp = b"\x00\x00\x00\x18ftypM4A "
    assert sniff_media_type(ftyp, "audio/mp4") == "audio/mp4"
    assert sniff_media_type(ftyp, "") == "audio/mp4"
    assert sniff_media_type(b"ID3\x03\x00", "") == "audio/mpeg"
    assert sniff_media_type(b"OggS\x00", "") == "audio/ogg"
    assert sniff_media_type(b"unknown", "") == "application/octet-stream"


def test_store_is_content_addressed(responses):
    data, duration = sample(responses, 0)
    store = AudioStore("audio", extensions={"audio/mp4": ".m4a"})
    first = store.add(AudioClip(data=data, media_type="audio/mp4", duration=duration))
    second = store.add(AudioClip(data=data, media_type="audio/mp4", duration=duration))
    assert first.href == second.href
    assert len(store.assets) == 1
    assert first.filename.endswith(".m4a")
    assert first.duration == pytest.approx(duration)


def test_store_keeps_different_clips_apart(responses):
    store = AudioStore("audio", extensions={"audio/mp4": ".m4a"})
    for index in range(3):
        data, duration = sample(responses, index)
        store.add(AudioClip(data=data, media_type="audio/mp4", duration=duration))
    assert len(store.assets) == 3
    assert [asset.href for asset in store.assets] == sorted(asset.href for asset in store.assets)


def test_store_probes_duration_when_missing(responses):
    data, expected = sample(responses, 1)
    store = AudioStore("audio", extensions={"audio/mp4": ".m4a"})
    asset = store.add(AudioClip(data=data, media_type="audio/mp4", duration=None))
    assert asset.duration == pytest.approx(expected, abs=1e-6)
