"""The build, split into resumable steps with on-disk checkpoints.

Each step reads the artifacts of the steps before it and writes its own, then
records the hash of its inputs in ``state.json``. A later run skips every step
whose inputs are unchanged, so a build can be interrupted after any step and
resumed at the next one::

    ingest     responses/*.json        -> blocks.db (text, word timings, clip bytes)
    structure  blocks.db               -> documents.json
    audio      blocks + documents      -> audio.json (clip index, bytes stay in the db)
    markup     blocks + documents      -> OEBPS/text/*.xhtml, nav.xhtml, book.css
    overlays   + audio index           -> OEBPS/overlays/*.smil, overlays.json
    package    OEBPS + manifests       -> the finished .epub
"""

from __future__ import annotations

import hashlib
import json
import mimetypes
import shutil
import time
import uuid
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import manifest as manifests
from ._version import __version__
from .audio import AudioAsset, AudioStore, clip_filename
from .config import EpubConfig
from .ingest import load_blocks
from .log import get_logger
from .markup import render_document, render_navigation, render_stylesheet
from .models import AudioClip, Block, Publication
from .overlays import build_pars, render_smil
from .package import (
    CONTAINER_XML,
    MIMETYPE,
    ManifestItem,
    SpineItem,
    render_package_document,
    write_epub,
)
from .parallel import map_parallel
from .state import (
    STATE_VERSION,
    STEPS,
    StateFile,
    StepRecord,
    document_from_dict,
    document_to_dict,
    hash_file,
    hash_tree,
    read_json,
    write_json,
)
from .store import BlockStore
from .structure import Document, build_documents, resolve_role

OEBPS = "OEBPS"
DB_NAME = "blocks.db"

log = get_logger("pipeline")


class BuildError(RuntimeError):
    """Raised when the book cannot be assembled."""


@dataclass(slots=True)
class BuildResult:
    output: Path
    documents: int
    blocks: int
    narrated_blocks: int
    audio_files: int
    overlays: int
    total_duration: float
    warnings: list[str]
    stopped_after: str | None = None
    next_step: str | None = None


@dataclass(slots=True)
class StepStatus:
    """What ``status`` reports for one step."""

    name: str
    state: str  # done | pending | stale | missing | failed
    detail: str = ""
    duration: float | None = None
    outputs: list[str] | None = None


STEP_TITLES = {
    "ingest": "read the input items",
    "structure": "group blocks into documents",
    "audio": "extract narration clips",
    "markup": "render XHTML",
    "overlays": "render media overlays",
    "package": "write the EPUB",
}

# Config keys that influence each step; a change re-runs that step and the ones
# after it. "section" covers a whole table, "section.field" a single option.
STEP_CONFIG: dict[str, tuple[str, ...]] = {
    "ingest": ("input", "structure.text_source"),
    "structure": ("structure", "book.title", "book.authors", "book.subtitle"),
    "audio": ("audio", "overlay.enabled"),
    "markup": ("book", "structure", "overlay", "style"),
    "overlays": ("overlay",),
    "package": ("book", "packaging", "accessibility", "audio.directory"),
}

# Upstream artifacts a step depends on, relative to the work directory.
STEP_INPUTS: dict[str, tuple[str, ...]] = {
    "ingest": (),
    "structure": (),
    "audio": ("documents.json",),
    "markup": ("documents.json",),
    "overlays": ("documents.json", "audio.json"),
    "package": ("documents.json", "audio.json", "overlays.json", OEBPS),
}

# Which block columns each step actually reads. Hashing only these keeps
# an edit to (say) a heading level from invalidating the audio step.
STEP_BLOCK_FIELDS: dict[str, tuple[str, ...]] = {
    "structure": ("id", "kind", "text", "transcript", "page", "block_order", "heading_level"),
    "audio": (),  # special-cased: clip ids and content hashes only
    "markup": ("id", "kind", "text", "words", "heading_level", "page", "block_order"),
    "overlays": ("id", "words"),
}

STEP_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "ingest": (DB_NAME,),
    "structure": ("documents.json",),
    "audio": ("audio.json",),
    "markup": (f"{OEBPS}/text", f"{OEBPS}/styles", f"{OEBPS}/nav.xhtml"),
    "overlays": ("overlays.json", f"{OEBPS}/overlays"),
    "package": (),
}


def default_workdir(config: EpubConfig) -> Path:
    """``pipeline.workdir`` when set, else ``<output dir>/.paper2epub``."""
    if config.pipeline.workdir.strip():
        return Path(config.pipeline.workdir)
    return Path(config.packaging.output).parent / ".paper2epub"


class Pipeline:
    """Runs (or inspects) the six build steps for one configuration."""

    def __init__(
        self,
        config: EpubConfig,
        *,
        workdir: str | Path | None = None,
        workers: int | None = None,
    ) -> None:
        self.config = config
        self.workdir = Path(workdir) if workdir else default_workdir(config)
        self.state = StateFile(self.workdir / "state.json")
        self.workers = config.pipeline.workers if workers is None else workers
        self._force = False
        self._checkpointed = bool(config.pipeline.resume)
        self._session: dict[str, StepRecord] = {}

    # -- inspection ---------------------------------------------------------

    def status(self) -> list[StepStatus]:
        """Current state of every step.

        This is a snapshot: a run re-evaluates each step after its predecessors
        have run, so a step reported ``done`` here may still re-run if an
        earlier step turns out to produce different output.
        """
        records = self.state.load()
        return [self._step_status(name, records.get(name)) for name in STEPS]

    def _step_status(self, name: str, record: StepRecord | None) -> StepStatus:
        if record is None:
            return StepStatus(name, "pending")
        outputs = list(record.outputs)
        if record.status == "failed":
            return StepStatus(name, "failed", record.error, record.duration, outputs)
        missing = [out for out in outputs if not self._output_exists(out)]
        if missing:
            return StepStatus(
                name, "missing", f"artifact gone: {missing[0]}", record.duration, outputs
            )
        if record.input_hash != self._input_hash(name):
            return StepStatus(name, "stale", "inputs changed", record.duration, outputs)
        return StepStatus(name, "done", "", record.duration, outputs)

    def next_step(self) -> str | None:
        for status in self.status():
            if status.state != "done":
                return status.name
        return None

    # -- execution ----------------------------------------------------------

    def run(
        self,
        *,
        force: bool = False,
        from_step: str | None = None,
        stop_after: str | None = None,
    ) -> BuildResult:
        self._check_step("from", from_step)
        self._check_step("stop-after", stop_after)
        if from_step and stop_after and STEPS.index(stop_after) < STEPS.index(from_step):
            raise BuildError("--stop-after cannot come before --from")

        self._force = force
        self._session = {}
        if self._checkpointed:
            start = self._start_index(force=force, from_step=from_step)
        else:
            start = STEPS.index(from_step) if from_step else 0
            log.info("checkpoints disabled (pipeline.resume = false): every step runs")
        if stop_after is not None and STEPS.index(stop_after) < start:
            following = STEPS[STEPS.index(stop_after) + 1]
            log.info("stopped after %s: already done", stop_after)
            return self._result(stopped_after=stop_after, next_step=following)
        if self._checkpointed and start == len(STEPS):
            log.info("every step is up to date, nothing to do")
            return self._result()

        log.info(
            "build start: %s -> %s (from %s)",
            self.config.input.database.strip() or self.config.input.directory,
            self.config.packaging.output,
            STEPS[start],
        )

        for name in STEPS[start:]:
            if self._checkpointed and not force and not from_step:
                record = self.state.load().get(name)
                if self._step_status(name, record).state == "done":
                    log.info("step %s: up to date", name)
                    if stop_after == name:
                        following = (
                            STEPS[STEPS.index(name) + 1] if name != STEPS[-1] else None
                        )
                        return self._result(stopped_after=name, next_step=following)
                    continue
            self._run_step(name)
            if stop_after == name:
                following = STEPS[STEPS.index(name) + 1] if name != STEPS[-1] else None
                log.info("stopped after %s", name)
                return self._result(stopped_after=name, next_step=following)

        log.info("build finished: %s", self.config.packaging.output)
        result = self._result()
        if not self.config.pipeline.keep_artifacts:
            self.clean_workdir()
        return result

    def _start_index(self, *, force: bool, from_step: str | None) -> int:
        if from_step:
            return STEPS.index(from_step)
        if force:
            return 0
        for index, status in enumerate(self.status()):
            if status.state != "done":
                return index
        return len(STEPS)

    def _check_step(self, option: str, value: str | None) -> None:
        if value is not None and value not in STEPS:
            raise BuildError(f"--{option}: unknown step {value!r} (choose from {', '.join(STEPS)})")

    def _run_step(self, name: str) -> None:
        log.info("step %s: %s", name, STEP_TITLES[name])
        started = time.monotonic()
        self._reset_step(name)
        try:
            summary, outputs = getattr(self, f"_step_{name}")()
        except BuildError as exc:
            self._record_failure(name, str(exc), time.monotonic() - started)
            raise
        except Exception as exc:
            self._record_failure(name, f"{type(exc).__name__}: {exc}", time.monotonic() - started)
            raise BuildError(f"{name} failed: {exc}") from exc

        record = StepRecord(
            name=name,
            input_hash=self._input_hash(name) if self._checkpointed else "",
            duration=time.monotonic() - started,
            outputs=outputs,
            summary=summary,
        )
        self._session[name] = record
        if self._checkpointed:
            records = self.state.load()
            records[name] = record
            self.state.save(records)
        log.info("step %s: done in %.2fs", name, record.duration)

    def _record_failure(self, name: str, error: str, duration: float) -> None:
        if not self._checkpointed:
            return
        records = self.state.load()
        records[name] = StepRecord(
            name=name,
            input_hash=self._input_hash(name),
            status="failed",
            duration=duration,
            error=error,
        )
        self.state.save(records)

    def clean_workdir(self) -> None:
        """Delete the work directory, but never the book inside it.

        ``pipeline.workdir`` may be the output directory itself, in which case a
        plain ``rmtree`` would delete the file that was just written.
        """
        workdir = self.workdir.resolve()
        if not workdir.exists():
            return
        output = Path(self.config.packaging.output).resolve()
        if not output.is_relative_to(workdir):
            shutil.rmtree(workdir, ignore_errors=True)
            return

        keep = {output}
        for parent in output.parents:
            if not parent.is_relative_to(workdir) or parent == workdir:
                break
            keep.add(parent)
        for child in workdir.iterdir():
            if child.resolve() in keep:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)

    def _reset_step(self, name: str) -> None:
        for relative in STEP_ARTIFACTS[name]:
            path = self.workdir / relative
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
            elif path.exists():
                path.unlink()

    # -- steps --------------------------------------------------------------

    def _step_ingest(self) -> tuple[dict[str, Any], list[str]]:
        report = load_blocks(self.config)
        resolver = AudioStore(
            self.config.audio.directory, extensions=self.config.audio.extensions
        )
        clips: dict[str, AudioAsset] = {}
        blocks: list[Block] = []
        for block in report.blocks:
            if block.audio is None:
                blocks.append(block)
                continue
            asset = resolver.add(block.audio)
            clips[asset.digest] = asset
            blocks.append(
                replace(
                    block,
                    audio=AudioClip(
                        data=b"",
                        media_type=asset.media_type,
                        duration=asset.duration,
                        sha256=asset.digest,
                    ),
                )
            )

        store = self.store()
        store.write(blocks, clips, source=self.config.input.directory)
        summary = store.summary()
        log.info(
            "ingest: %d block(s), %d clip(s), %.1f MB stored",
            summary["blocks"],
            summary["clips"],
            summary["bytes"] / 1e6,
        )
        return (
            {
                "blocks": summary["blocks"],
                "clips": summary["clips"],
                "bytes": summary["bytes"],
                "warnings": list(report.warnings),
            },
            [DB_NAME],
        )

    def _step_structure(self) -> tuple[dict[str, Any], list[str]]:
        blocks = self.blocks()
        documents = build_documents(
            blocks, self.config, book_title=self.publication(blocks).title
        )
        if not documents:
            raise BuildError("no renderable content: every block was skipped or empty")
        log.info("documents: %d", len(documents))
        write_json(
            self.workdir / "documents.json",
            {
                "version": STATE_VERSION,
                "documents": [document_to_dict(document) for document in documents],
            },
        )
        return {"documents": len(documents)}, ["documents.json"]

    def _step_audio(self) -> tuple[dict[str, Any], list[str]]:
        rendered = self.rendered_ids()
        store = self.store()
        sizes = {row[0]: row[3] for row in store.clips()}
        directory = self.config.audio.directory.strip("/") or "audio"

        clips: list[dict[str, Any]] = []
        if self.config.overlay.enabled:
            for block in store.blocks():
                clip = block.audio
                if clip is None or block.id not in rendered:
                    continue
                filename = clip_filename(
                    clip.sha256, clip.media_type, self.config.audio.extensions
                )
                clips.append(
                    {
                        "block": block.id,
                        "sha256": clip.sha256,
                        "filename": filename,
                        "href": f"{directory}/{filename}",
                        "media_type": clip.media_type,
                        "duration": clip.duration or 0.0,
                        "bytes": sizes.get(clip.sha256, 0),
                    }
                )

        write_json(
            self.workdir / "audio.json",
            {"version": STATE_VERSION, "clips": clips},
        )

        warnings: list[str] = []
        if self.config.overlay.enabled and not clips:
            warnings.append(
                "no audio found: the EPUB is generated without media overlays"
            )
        return (
            {
                "clips": len(clips),
                "files": len({clip["sha256"] for clip in clips}),
                "duration": sum(clip["duration"] for clip in clips),
                "warnings": warnings,
            },
            ["audio.json"],
        )

    def _step_markup(self) -> tuple[dict[str, Any], list[str]]:
        blocks = self.blocks()
        documents = self.documents(blocks)
        publication = self.publication(blocks)
        word_spans = (
            self.config.overlay.enabled and self.config.overlay.granularity == "word"
        )

        def render(document: Document) -> tuple[str, str]:
            return document.href, render_document(
                document,
                publication=publication,
                config=self.config,
                word_spans=word_spans,
            )

        files = dict(map_parallel(render, documents, workers=self.workers))
        files["nav.xhtml"] = render_navigation(
            documents, publication=publication, config=self.config
        )
        files["styles/book.css"] = render_stylesheet(self.config)
        for relative, text in files.items():
            target = self.workdir / OEBPS / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return {"documents": len(documents)}, [OEBPS]

    def _step_overlays(self) -> tuple[dict[str, Any], list[str]]:
        documents = self.documents()
        assets = self.assets()

        def render(document: Document) -> tuple[Document, str, float] | None:
            pars = build_pars(document, assets, self.config)
            if not pars:
                return None
            duration = sum(par.duration for par in pars)
            return document, render_smil(document, pars, total_duration=duration), duration

        overlays: dict[str, dict[str, Any]] = {}
        if self.config.overlay.enabled:
            for outcome in map_parallel(render, documents, workers=self.workers):
                if outcome is None:
                    continue
                document, smil, duration = outcome
                target = self.workdir / OEBPS / document.smil_href
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(smil, encoding="utf-8")
                overlays[f"smil-{document.number}"] = {
                    "href": document.smil_href,
                    "duration": duration,
                }
        write_json(
            self.workdir / "overlays.json",
            {"version": STATE_VERSION, "overlays": overlays},
        )
        return (
            {
                "overlays": len(overlays),
                "duration": sum(entry["duration"] for entry in overlays.values()),
            },
            ["overlays.json"],
        )

    def _step_package(self) -> tuple[dict[str, Any], list[str]]:
        blocks = self.blocks()
        documents = self.documents(blocks)
        publication = self.publication(blocks)
        overlays = read_json(self.workdir / "overlays.json")["overlays"]
        clips = read_json(self.workdir / "audio.json")["clips"]
        warnings: list[str] = []

        entries: dict[str, bytes] = {
            "mimetype": MIMETYPE.encode("ascii"),
            "META-INF/container.xml": CONTAINER_XML.encode("utf-8"),
        }
        root = self.workdir / OEBPS
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            entries[f"{OEBPS}/{path.relative_to(root).as_posix()}"] = path.read_bytes()
        store = self.store()
        unique_clips = list({clip["href"]: clip for clip in clips}.values())
        for clip in unique_clips:
            data = store.clip_bytes(clip["sha256"])
            if data is None:
                raise BuildError(f"clip {clip['sha256']} is missing from {DB_NAME}")
            entries[f"{OEBPS}/{clip['href']}"] = data

        manifest = [
            ManifestItem("nav", "nav.xhtml", "application/xhtml+xml", properties="nav"),
            ManifestItem("css", "styles/book.css", "text/css"),
        ]
        spine = (
            [SpineItem("nav", linear=False)]
            if self.config.packaging.include_nav_in_spine
            else []
        )
        for document in documents:
            item = ManifestItem(
                f"doc-{document.number}", document.href, "application/xhtml+xml"
            )
            smil_id = f"smil-{document.number}"
            if smil_id in overlays:
                item = replace(item, media_overlay=smil_id)
            manifest.append(item)
            spine.append(SpineItem(f"doc-{document.number}"))

        manifest += [
            ManifestItem(smil_id, entry["href"], "application/smil+xml")
            for smil_id, entry in overlays.items()
        ]
        manifest += [
            ManifestItem(f"audio-{index}", clip["href"], clip["media_type"])
            for index, clip in enumerate(unique_clips, start=1)
        ]

        cover = _load_cover(self.config.book.cover_image, warnings)
        if cover is not None:
            href, media_type, data = cover
            entries[f"{OEBPS}/{href}"] = data
            manifest.append(
                ManifestItem("cover-image", href, media_type, properties="cover-image")
            )

        overlay_durations = {
            smil_id: entry["duration"] for smil_id, entry in overlays.items()
        }
        total_duration = sum(overlay_durations.values())
        entries[f"{OEBPS}/package.opf"] = render_package_document(
            publication=publication,
            config=self.config,
            manifest=manifest,
            spine=spine,
            overlay_durations=overlay_durations,
            total_duration=total_duration,
            has_audio=bool(clips),
            has_pages=any(document.pages() for document in documents),
        ).encode("utf-8")

        _assert_manifest_complete(manifest, entries)
        output = write_epub(
            self.config.packaging.output,
            entries,
            compression_level=self.config.packaging.compression_level,
            store_extensions=self.config.packaging.store_extensions,
            reproducible=self.config.packaging.reproducible,
        )
        return (
            {"output": str(output), "entries": len(entries), "warnings": warnings},
            [str(output.resolve())],
        )

    # -- artifacts ----------------------------------------------------------

    def rendered_ids(self) -> set[str]:
        """Block ids that made it into a document, straight from documents.json."""
        path = self.workdir / "documents.json"
        if not path.is_file():
            return set()
        payload = read_json(path)
        return {
            entry["block"]
            for document in payload["documents"]
            for entry in document["items"]
        }

    def store(self) -> BlockStore:
        return BlockStore(self.workdir / DB_NAME)

    def blocks(self) -> list[Block]:
        return self.store().blocks()

    def documents(self, blocks: list[Block] | None = None) -> list[Document]:
        lookup = {block.id: block for block in (blocks or self.blocks())}
        payload = read_json(self.workdir / "documents.json")
        return [
            document_from_dict(entry, lookup) for entry in payload["documents"]
        ]

    def assets(self) -> dict[str, AudioAsset]:
        path = self.workdir / "audio.json"
        if not path.is_file():
            return {}
        return {
            clip["block"]: AudioAsset(
                digest=clip["sha256"],
                filename=clip["filename"],
                href=clip["href"],
                media_type=clip["media_type"],
                data=b"",
                duration=clip["duration"],
            )
            for clip in read_json(path)["clips"]
        }

    def publication(self, blocks: list[Block]) -> Publication:
        title = self.config.book.title.strip() or _derived_title(blocks, self.config)
        authors = [
            author for author in self.config.book.authors if author.strip()
        ] or _derived_authors(blocks, self.config)
        book = self.config.book
        return Publication(
            title=title,
            language=book.language,
            identifier=book.identifier.strip()
            or _derived_identifier(blocks, title, authors),
            authors=tuple(authors),
            publisher=book.publisher,
            description=book.description,
            subjects=tuple(book.subjects),
            rights=book.rights,
            date=book.date,
            modified=book.modified.strip() or _modified_stamp(self.config),
            series=book.series,
            series_index=book.series_index,
            subtitle=book.subtitle.strip() or _derived_subtitle(blocks, self.config),
        )

    # -- fingerprints -------------------------------------------------------

    def _input_hash(self, name: str) -> str:
        digest = hashlib.sha256()
        digest.update(f"v{STATE_VERSION}:{__version__}:{name}".encode())
        digest.update(self._config_slice(name).encode("utf-8"))
        if name in STEP_BLOCK_FIELDS:
            digest.update(b"blocks\0")
            digest.update(self._blocks_digest(name).encode("ascii"))
            digest.update(b"\0")
        for relative in STEP_INPUTS[name]:
            path = self.workdir / relative
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            if path.is_dir():
                digest.update(hash_tree(path).encode("ascii"))
            elif path.is_file():
                digest.update(hash_file(path).encode("ascii"))
            else:
                digest.update(b"-")
            digest.update(b"\0")
        if name == "ingest":
            digest.update(self._responses_hash().encode("ascii"))
        return digest.hexdigest()

    def _blocks_digest(self, name: str) -> str:
        """Fingerprint only the block fields that ``name`` consumes."""
        store = self.store()
        if not store.path.is_file():
            return "-"
        if name == "audio":
            payload: Any = {
                "clips": [
                    [row[0], row[1], row[2], round(float(row[3] or 0.0), 6)]
                    for row in store.rows(
                        ("id", "audio_sha256", "audio_media_type", "audio_duration")
                    )
                    if row[1]
                ],
                "rendered": sorted(self.rendered_ids()),
            }
        else:
            payload = [list(row) for row in store.rows(STEP_BLOCK_FIELDS[name])]
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()

    def _config_slice(self, name: str) -> str:
        values: dict[str, Any] = {}
        for key in STEP_CONFIG[name]:
            section, _, field_name = key.partition(".")
            data = getattr(self.config, section)
            values[key] = getattr(data, field_name) if field_name else asdict(data)
        return json.dumps(values, sort_keys=True, default=str)

    def _responses_hash(self) -> str:
        digest = hashlib.sha256()
        database = self.config.input.database.strip()
        if database:
            path = Path(database).expanduser()
            digest.update(path.name.encode("utf-8"))
            if path.is_file():
                stat = path.stat()
                # Hashing a multi-hundred-MB database on every status call would
                # cost more than the ingest it guards; size and mtime are enough.
                digest.update(f"{stat.st_size}:{stat.st_mtime_ns}".encode("ascii"))
            else:
                digest.update(b"-")
            return digest.hexdigest()

        directory = Path(self.config.input.directory)
        try:
            manifest = manifests.resolve(self.config)
        except manifests.ManifestError:
            manifest = None
        if manifest is not None:
            digest.update(manifest.name.encode("utf-8"))
            digest.update(b"\0")
            digest.update(hash_file(manifest).encode("ascii"))
            digest.update(b"\0")
        if directory.is_dir():
            paths = sorted(
                path
                for path in directory.glob(self.config.input.pattern)
                if path.is_file()
            )
            for path in paths:
                digest.update(path.name.encode("utf-8"))
                digest.update(b"\0")
                digest.update(hash_file(path).encode("ascii"))
                digest.update(b"\0")
        return digest.hexdigest()

    def _output_exists(self, relative: str) -> bool:
        path = Path(relative)
        return path.is_file() if path.is_absolute() else (self.workdir / path).exists()

    # -- result -------------------------------------------------------------

    def _result(
        self, *, stopped_after: str | None = None, next_step: str | None = None
    ) -> BuildResult:
        records = self.state.load() if self._checkpointed else {}
        records.update(self._session)

        def summary(name: str, key: str, default: Any = 0) -> Any:
            record = records.get(name)
            return record.summary.get(key, default) if record else default

        warnings: list[str] = []
        for name in ("ingest", "audio", "package"):
            warnings.extend(summary(name, "warnings", []))

        return BuildResult(
            output=Path(self.config.packaging.output),
            documents=summary("structure", "documents"),
            blocks=summary("ingest", "blocks"),
            narrated_blocks=summary("audio", "clips"),
            audio_files=summary("audio", "files"),
            overlays=summary("overlays", "overlays"),
            total_duration=summary("overlays", "duration", 0.0),
            warnings=warnings,
            stopped_after=stopped_after,
            next_step=next_step,
        )


# ---------------------------------------------------------------------------
# Publication metadata
# ---------------------------------------------------------------------------


def _derived_title(blocks: list[Block], config: EpubConfig) -> str:
    for block in blocks:
        role = resolve_role(block, config.structure.block_types)
        if role.is_heading and role.level == 1 and block.text.strip():
            return block.text.strip()
    for block in blocks:
        if block.text.strip():
            return block.text.strip()
    return "Untitled"


def _derived_subtitle(blocks: list[Block], config: EpubConfig) -> str:
    for block in blocks:
        if resolve_role(block, config.structure.block_types).css_class == "subtitle":
            return block.text.strip()
    return ""


def _derived_authors(blocks: list[Block], config: EpubConfig) -> list[str]:
    authors: list[str] = []
    for block in blocks:
        role = resolve_role(block, config.structure.block_types)
        name = block.text.strip()
        if role.css_class in {"byline", "author", "credit"} and name and name not in authors:
            authors.append(name)
    return authors


def _derived_identifier(blocks: list[Block], title: str, authors: list[str]) -> str:
    digest = hashlib.sha256()
    digest.update(title.encode("utf-8"))
    digest.update("\x00".join(authors).encode("utf-8"))
    for block in blocks:
        digest.update(block.id.encode("utf-8"))
        digest.update(block.text.encode("utf-8"))
    return f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_OID, digest.hexdigest())}"


def _modified_stamp(config: EpubConfig) -> str:
    """Newest input mtime, so rebuilds stay byte-identical but bump with content."""
    directory = Path(config.input.directory)
    paths = sorted(directory.glob(config.input.pattern)) if directory.is_dir() else []
    newest = max((path.stat().st_mtime for path in paths), default=None)
    moment = (
        datetime.fromtimestamp(newest, tz=UTC)
        if newest is not None
        else datetime.now(tz=UTC)
    )
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def _load_cover(path: str, warnings: list[str]) -> tuple[str, str, bytes] | None:
    if not path.strip():
        return None
    source = Path(path)
    if not source.is_file():
        warnings.append(f"cover image not found, continuing without it: {source}")
        return None
    media_type = mimetypes.guess_type(source.name)[0] or ""
    if not media_type.startswith("image/"):
        warnings.append(f"cover image is not a recognised image type: {source}")
        return None
    return f"images/{source.name}", media_type, source.read_bytes()


def _assert_manifest_complete(
    manifest: list[ManifestItem], entries: dict[str, bytes]
) -> None:
    missing = [item.href for item in manifest if f"{OEBPS}/{item.href}" not in entries]
    if missing:
        raise BuildError(f"manifest references missing files: {', '.join(missing)}")
