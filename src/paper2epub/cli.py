"""Command line interface: ``paper2epub build`` and ``paper2epub config``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .builder import BuildError, BuildResult, build_epub
from .config import ConfigError, EpubConfig, load_config
from .ingest import IngestError
from .log import configure_logging, get_logger


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="paper2epub",
        description="Build an EPUB 3 book with read-aloud audio from response_*.json files.",
    )
    parser.add_argument("--version", action="version", version=f"paper2epub {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    build = commands.add_parser("build", help="assemble the EPUB")
    _add_config_options(build)
    build.add_argument("-o", "--output", metavar="PATH", help="output .epub path")
    build.add_argument("-r", "--responses", metavar="DIR", help="directory with response files")
    build.add_argument("--title", help="override dc:title")
    build.add_argument(
        "--author", action="append", default=[], metavar="NAME", help="repeatable; overrides dc:creator"
    )
    build.add_argument("--language", metavar="TAG", help="override dc:language, e.g. en-GB")
    build.add_argument("--no-overlays", action="store_true", help="build a text-only EPUB")
    build.add_argument(
        "--granularity",
        choices=("word", "block"),
        help="media overlay granularity (default: word)",
    )
    build.add_argument("-q", "--quiet", action="store_true", help="only print warnings and errors")
    build.add_argument("-v", "--verbose", action="store_true", help="debug logging, mirrored to stderr")
    build.add_argument("--log-file", metavar="PATH", help="write the progress log here")
    build.add_argument("--no-log", action="store_true", help="do not write a progress log")

    dump = commands.add_parser("config", help="print the effective configuration as JSON")
    _add_config_options(dump)
    return parser


def _add_config_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c", "--config", metavar="FILE", help="configuration file (.toml, .json or .yaml)"
    )
    parser.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        metavar="SECTION.KEY=VALUE",
        help="override a single option, repeatable (e.g. --set packaging.compression_level=9)",
    )


def _collect_overrides(args: argparse.Namespace) -> list[str]:
    overrides = list(args.overrides)
    if getattr(args, "output", None):
        overrides.append(f"packaging.output={json.dumps(args.output)}")
    if getattr(args, "responses", None):
        overrides.append(f"input.directory={json.dumps(args.responses)}")
    if getattr(args, "title", None):
        overrides.append(f"book.title={json.dumps(args.title)}")
    if getattr(args, "language", None):
        overrides.append(f"book.language={json.dumps(args.language)}")
    authors = getattr(args, "author", None)
    if authors:
        overrides.append(f"book.authors={json.dumps(authors)}")
    if getattr(args, "no_overlays", False):
        overrides.append("overlay.enabled=false")
    if getattr(args, "granularity", None):
        overrides.append(f"overlay.granularity={json.dumps(args.granularity)}")
    return overrides


def _load(args: argparse.Namespace) -> EpubConfig:
    return load_config(args.config, _collect_overrides(args))


def _report(result: BuildResult, *, quiet: bool, log_path: Path | None = None) -> None:
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if quiet:
        return
    duration = result.total_duration
    print(f"wrote {result.output} ({result.output.stat().st_size / 1024:.1f} KiB)")
    print(
        f"  {result.blocks} blocks, {result.documents} documents, "
        f"{result.overlays} media overlays, {result.audio_files} audio files, "
        f"{duration:.1f}s of narration"
    )
    if log_path is not None:
        print(f"  log: {log_path}")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] not in {"build", "config", "-h", "--help", "--version"}:
        argv.insert(0, "build")
    elif not argv:
        argv = ["build"]

    args = build_parser().parse_args(argv)
    try:
        config = _load(args)
        if args.command == "config":
            print(json.dumps(config.to_mapping(), indent=2, ensure_ascii=False))
            return 0
        if args.no_log:
            config.logging.enabled = False
        if args.log_file:
            config.logging.file = args.log_file
        log_path = configure_logging(config.logging, verbose=args.verbose)
        log = get_logger("cli")
        log.info("paper2epub %s: build start", __version__)
        result = build_epub(config)
    except (ConfigError, IngestError, BuildError, OSError) as exc:
        get_logger("cli").error("%s: %s", type(exc).__name__, exc)
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ConfigError) else 1
    get_logger("cli").info("build finished")
    _report(result, quiet=args.quiet, log_path=log_path)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
