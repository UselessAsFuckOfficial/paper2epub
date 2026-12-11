"""Public build entry point; the steps themselves live in :mod:`paper2epub.pipeline`."""

from __future__ import annotations

from .config import EpubConfig
from .pipeline import BuildError, BuildResult, Pipeline

__all__ = ["BuildError", "BuildResult", "build_epub"]


def build_epub(config: EpubConfig) -> BuildResult:
    """Run every step that is not up to date and return the result."""
    return Pipeline(config).run()
