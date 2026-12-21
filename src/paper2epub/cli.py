"""Command line interface: ``paper2epub build`` and ``paper2epub config``."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .builder import BuildError, BuildResult
from .config import ConfigError, EpubConfig, load_config
from .ingest import IngestError
from .log import configure_logging, get_logger
from .pipeline import Pipeline
from .state import STEPS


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
    build.add_argument(
        "--stop-after",
        choices=STEPS,
        metavar="STEP",
        help="stop after STEP; a later build resumes at the next one",
    )
    build.add_argument(
        "--from",
        dest="from_step",
        choices=STEPS,
        metavar="STEP",
        help="re-run from STEP onwards, ignoring the earlier checkpoints",
    )
    build.add_argument("--force", action="store_true", help="re-run every step")
    build.add_argument(
        "--no-resume",
        dest="resume",
        action="store_false",
        help="skip checkpointing entirely: run every step and write no state",
    )
    build.add_argument(
        "--clean", action="store_true", help="remove the work directory before building"
    )
    build.add_argument(
        "--database", metavar="FILE", help="SQLite input with an items table"
    )
    build.add_argument("--workdir", metavar="DIR", help="pipeline work directory")
    build.add_argument(
        "--workers",
        type=int,
        metavar="N",
        help="worker threads for the independent parts (0 = serial)",
    )

    dump = commands.add_parser("config", help="print the effective configuration as JSON")
    _add_config_options(dump)

    status = commands.add_parser("status", help="show which build steps are done")
    _add_config_options(status)
    status.add_argument("-o", "--output", metavar="PATH", help="output .epub path")
    status.add_argument("-r", "--responses", metavar="DIR", help="directory with response files")
    status.add_argument(
        "--database", metavar="FILE", help="SQLite input with an items table"
    )
    status.add_argument("--workdir", metavar="DIR", help="pipeline work directory")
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
    if getattr(args, "database", None):
        overrides.append(f"input.database={json.dumps(args.database)}")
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
    if getattr(args, "resume", True) is False:
        overrides.append("pipeline.resume=false")
    return overrides


def _load(args: argparse.Namespace) -> EpubConfig:
    return load_config(args.config, _collect_overrides(args))


def _report(result: BuildResult, *, quiet: bool, log_path: Path | None = None) -> None:
    for warning in result.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    if quiet:
        return
    if result.stopped_after is not None:
        print(f"stopped after {result.stopped_after}")
        if result.next_step:
            print(f"  next: {result.next_step} - run `paper2epub build` to continue")
        if log_path is not None:
            print(f"  log: {log_path}")
        return
    duration = result.total_duration
    try:
        size = f"{result.output.stat().st_size / 1024:.1f} KiB"
    except OSError:
        size = "missing"
    print(f"wrote {result.output} ({size})")
    print(
        f"  {result.blocks} blocks, {result.documents} documents, "
        f"{result.overlays} media overlays, {result.audio_files} audio files, "
        f"{duration:.1f}s of narration"
    )
    if log_path is not None:
        print(f"  log: {log_path}")


def _print_status(pipeline: Pipeline, config: EpubConfig) -> int:
    statuses = pipeline.status()
    width = max(len(status.name) for status in statuses)
    print(f"work dir: {pipeline.workdir}")
    print(f"{'step'.ljust(width)}  {'state':<8} {'time':>7}  artifacts")
    for status in statuses:
        timing = "-" if status.duration is None else f"{status.duration:.2f}s"
        artifacts = ", ".join(status.outputs or []) or "-"
        detail = f"  ({status.detail})" if status.detail else ""
        print(f"{status.name.ljust(width)}  {status.state:<8} {timing:>7}  {artifacts}{detail}")
    pending = next((status.name for status in statuses if status.state != "done"), None)
    if pending is None:
        print(f"\nall steps are done; the book is at {config.packaging.output}")
    else:
        print(f"\nnext: {pending} - run `paper2epub build` to continue")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    commands = {"build", "config", "status", "-h", "--help", "--version"}
    if argv and argv[0] not in commands:
        argv.insert(0, "build")
    elif not argv:
        argv = ["build"]

    args = build_parser().parse_args(argv)
    try:
        config = _load(args)
        if args.command == "config":
            print(json.dumps(config.to_mapping(), indent=2, ensure_ascii=False))
            return 0
        pipeline = Pipeline(
            config,
            workdir=getattr(args, "workdir", None),
            workers=getattr(args, "workers", None),
        )
        if args.command == "status":
            return _print_status(pipeline, config)
        if getattr(args, "clean", False):
            pipeline.clean_workdir()
        if args.no_log:
            config.logging.enabled = False
        if args.log_file:
            config.logging.file = args.log_file
        log_path = configure_logging(config.logging, verbose=args.verbose)
        log = get_logger("cli")
        log.info("paper2epub %s: build start", __version__)
        result = pipeline.run(
            force=args.force,
            from_step=args.from_step,
            stop_after=args.stop_after,
        )
    except (ConfigError, IngestError, BuildError, OSError) as exc:
        get_logger("cli").error("%s: %s", type(exc).__name__, exc)
        print(f"error: {exc}", file=sys.stderr)
        return 2 if isinstance(exc, ConfigError) else 1
    get_logger("cli").info("build finished")
    _report(result, quiet=args.quiet, log_path=log_path)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
