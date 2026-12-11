import pytest

from paper2epub.builder import build_epub
from paper2epub.cli import main
from paper2epub.config import ConfigError, LogConfig, load_config
from paper2epub.log import configure_logging, get_logger


@pytest.fixture(autouse=True)
def reset_logging():
    yield
    configure_logging(LogConfig(enabled=False), console=False)


def test_writes_to_file_and_creates_directories(tmp_path):
    path = tmp_path / "nested" / "build.log"
    assert configure_logging(LogConfig(file=str(path)), console=False) == path
    get_logger("test").info("hello from the builder")
    assert "hello from the builder" in path.read_text(encoding="utf-8")


def test_rotation_keeps_the_log_size_bound(tmp_path):
    path = tmp_path / "build.log"
    configure_logging(
        LogConfig(file=str(path), max_bytes=2048, backups=2), console=False
    )
    log = get_logger("rotate")
    for index in range(400):
        log.info("record %04d %s", index, "x" * 60)

    files = sorted(tmp_path.glob("build.log*"))
    assert [item.name for item in files] == ["build.log", "build.log.1", "build.log.2"]
    assert all(item.stat().st_size <= 2048 for item in files)
    assert sum(item.stat().st_size for item in files) <= 2048 * 3
    assert "record 0000" not in (tmp_path / "build.log").read_text(encoding="utf-8")


def test_disabled_writes_nothing(tmp_path):
    path = tmp_path / "build.log"
    assert configure_logging(LogConfig(enabled=False, file=str(path)), console=False) is None
    get_logger("test").warning("should not be written")
    assert not path.exists()


def test_verbose_lowers_the_threshold(tmp_path):
    path = tmp_path / "build.log"
    configure_logging(
        LogConfig(file=str(path), level="WARNING"), verbose=True, console=False
    )
    get_logger("test").debug("detail line")
    assert "detail line" in path.read_text(encoding="utf-8")


def test_console_output_can_be_forced(tmp_path, capsys):
    configure_logging(LogConfig(file=str(tmp_path / "b.log")), console=True)
    get_logger("test").info("mirrored")
    assert "mirrored" in capsys.readouterr().err


def test_bad_level_is_rejected(tmp_path):
    with pytest.raises(ConfigError, match="logging.level"):
        load_config(None, overrides=['logging.level="loud"'])


def test_bad_sizes_are_rejected():
    with pytest.raises(ConfigError, match="logging.max_bytes"):
        load_config(None, overrides=["logging.max_bytes=10"])
    with pytest.raises(ConfigError, match="logging.backups"):
        load_config(None, overrides=["logging.backups=0"])


def test_section_is_read_from_toml(tmp_path):
    path = tmp_path / "epub.toml"
    path.write_text(
        "[logging]\nlevel = \"debug\"\nmax_bytes = 4096\nbackups = 1\n", encoding="utf-8"
    )
    config = load_config(path)
    assert config.logging.level == "debug"
    assert config.logging.max_bytes == 4096
    assert config.logging.backups == 1


def test_build_records_progress(config, tmp_path):
    path = tmp_path / "build.log"
    configure_logging(LogConfig(file=str(path)), console=False)
    result = build_epub(config)

    text = path.read_text(encoding="utf-8")
    assert "build start" in text
    assert "blocks: 3 usable" in text
    assert "documents: 1" in text
    assert f"wrote {result.output}" in text


def test_cli_writes_the_log_and_reports_it(root, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    output = tmp_path / "book.epub"
    code = main(
        [
            "build",
            "-c",
            str(root / "config" / "sample.epub.toml"),
            "-r",
            str(root / "responses"),
            "-o",
            str(output),
        ]
    )

    assert code == 0
    log_path = tmp_path / "logs" / "paper2epub.log"
    assert log_path.is_file()
    text = log_path.read_text(encoding="utf-8")
    assert "build start" in text and "build finished" in text
    assert f"log: {log_path}" in capsys.readouterr().out


def test_cli_log_file_override(root, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    log_path = tmp_path / "elsewhere" / "custom.log"
    code = main(
        [
            "build",
            "-c",
            str(root / "config" / "sample.epub.toml"),
            "-r",
            str(root / "responses"),
            "-o",
            str(tmp_path / "book.epub"),
            "--log-file",
            str(log_path),
        ]
    )

    assert code == 0
    assert log_path.is_file()
    assert not (tmp_path / "logs").exists()


def test_cli_no_log_creates_no_file(root, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    code = main(
        [
            "build",
            "-c",
            str(root / "config" / "sample.epub.toml"),
            "-r",
            str(root / "responses"),
            "-o",
            str(tmp_path / "book.epub"),
            "--no-log",
        ]
    )

    assert code == 0
    assert not (tmp_path / "logs").exists()


def test_verbose_console_survives_no_log(tmp_path, capsys):
    path = tmp_path / "build.log"
    assert configure_logging(LogConfig(enabled=False, file=str(path)), verbose=True) is None
    get_logger("test").info("visible on the terminal")
    assert "visible on the terminal" in capsys.readouterr().err
    assert not path.exists()
