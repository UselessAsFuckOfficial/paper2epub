"""paper2epub - turn Paper2Audio response files into an EPUB 3 book with narration."""

from ._version import __version__
from .builder import BuildError, BuildResult, build_epub
from .config import ConfigError, EpubConfig, load_config
from .log import configure_logging, get_logger
from .pipeline import Pipeline, StepStatus

__all__ = [
    "BuildError",
    "BuildResult",
    "ConfigError",
    "EpubConfig",
    "Pipeline",
    "StepStatus",
    "__version__",
    "build_epub",
    "configure_logging",
    "get_logger",
    "load_config",
]
