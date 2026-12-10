import json

import pytest

from paper2epub.config import ConfigError, load_config


def write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_when_file_is_empty(tmp_path):
    config = load_config(write(tmp_path, "epub.toml", ""))
    assert config.book.language == "en"
    assert config.packaging.compression_level == 6
    assert config.overlay.granularity == "word"
    assert config.structure.block_types["watermark"] == "skip"


def test_shipped_config_is_valid(root):
    config = load_config(root / "config" / "sample.epub.toml")
    assert config.packaging.output.endswith(".epub")
    assert config.audio.extensions["audio/mp4"] == ".m4a"


def test_unknown_option_is_rejected(tmp_path):
    path = write(tmp_path, "epub.toml", '[book]\ntitel = "typo"\n')
    with pytest.raises(ConfigError, match="book.titel: unknown option"):
        load_config(path)


def test_unknown_section_is_rejected(tmp_path):
    path = write(tmp_path, "epub.toml", "[packging]\nlevel = 1\n")
    with pytest.raises(ConfigError, match="packging: unknown configuration section"):
        load_config(path)


def test_wrong_type_is_rejected(tmp_path):
    path = write(tmp_path, "epub.toml", "[packaging]\ncompression_level = 42\n")
    with pytest.raises(ConfigError, match="compression_level: expected 0-9"):
        load_config(path)


def test_invalid_enum_is_rejected(tmp_path):
    path = write(tmp_path, "epub.toml", '[overlay]\ngranularity = "sentence"\n')
    with pytest.raises(ConfigError, match="overlay.granularity"):
        load_config(path)


def test_cli_override_wins_over_file(tmp_path):
    path = write(
        tmp_path,
        "epub.toml",
        '[book]\ntitle = "From file"\n[packaging]\ncompression_level = 1\n',
    )
    config = load_config(
        path, overrides=["book.title=\"From CLI\"", "packaging.compression_level=9"]
    )
    assert config.book.title == "From CLI"
    assert config.packaging.compression_level == 9


def test_override_creates_nested_tables(tmp_path):
    config = load_config(
        write(tmp_path, "epub.toml", ""), overrides=["audio.extensions.audio/flac=.flac"]
    )
    assert config.audio.extensions["audio/flac"] == ".flac"


def test_json_config_is_supported(tmp_path):
    path = write(
        tmp_path,
        "epub.json",
        json.dumps({"book": {"title": "JSON", "subjects": ["a", "b"]}}),
    )
    config = load_config(path)
    assert config.book.title == "JSON"
    assert config.book.subjects == ["a", "b"]


def test_missing_file_raises(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_config(tmp_path / "nope.toml")


def test_malformed_override_raises(tmp_path):
    with pytest.raises(ConfigError, match="expected 'section.option=value'"):
        load_config(write(tmp_path, "epub.toml", ""), overrides=["nonsense"])
