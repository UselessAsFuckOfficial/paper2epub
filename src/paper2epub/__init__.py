"""paper2epub - turn Paper2Audio response files into an EPUB 3 book with narration."""

from .builder import BuildError, BuildResult, build_epub
from .config import ConfigError, EpubConfig, load_config
from .log import configure_logging, get_logger

__version__ = "0.1.0"

__all__ = [
    "BuildError",
    "BuildResult",
    "ConfigError",
    "EpubConfig",
    "__version__",
    "build_epub",
    "configure_logging",
    "get_logger",
    "load_config",
]
