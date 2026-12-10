"""paper2epub - turn Paper2Audio response files into an EPUB 3 book with narration."""

from .builder import BuildError, BuildResult, build_epub
from .config import ConfigError, EpubConfig, load_config

__version__ = "0.1.0"

__all__ = [
    "BuildError",
    "BuildResult",
    "ConfigError",
    "EpubConfig",
    "__version__",
    "build_epub",
    "load_config",
]
