import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from paper2epub.builder import build_epub
from paper2epub.config import load_config


@pytest.fixture(scope="session")
def root() -> Path:
    return ROOT


@pytest.fixture(scope="session")
def responses() -> Path:
    return ROOT / "responses"


@pytest.fixture
def config(tmp_path: Path, responses: Path):
    return load_config(
        ROOT / "config" / "sample.epub.toml",
        overrides=[
            f"input.directory={json.dumps(str(responses))}",
            f"packaging.output={json.dumps(str(tmp_path / 'book.epub'))}",
        ],
    )


@pytest.fixture
def built(config):
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        yield result, archive
