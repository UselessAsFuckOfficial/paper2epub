"""The build, split into resumable steps with on-disk checkpoints.

Each step reads the artifacts of the steps before it and writes its own, then
records the hash of its inputs in ``state.json``. A later run skips every step
whose inputs are unchanged, so a build can be interrupted after any step and
resumed at the next one::

    ingest     responses/*.json        -> blocks.json
    structure  blocks.json             -> documents.json
    audio      blocks + documents      -> audio/*.m4a, audio/manifest.json
    markup     blocks + documents      -> OEBPS/text/*.xhtml, nav.xhtml, book.css
    overlays   + audio manifest        -> OEBPS/overlays/*.smil, overlays.json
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

from ._version import __version__
from .audio import AudioAsset, AudioStore
from .config import EpubConfig
from .ingest import load_blocks
from .log import get_logger
from .markup import render_document, render_navigation, render_stylesheet
from .models import Block, Publication
from .overlays import build_pars, render_smil
from .package import (
    CONTAINER_XML,
    MIMETYPE,
    ManifestItem,
    SpineItem,
    render_package_document,
    write_epub,
)
from .state import (
    STATE_VERSION,
    STEPS,
    StateFile,
    StepRecord,
    block_from_dict,
    block_to_dict,
    document_from_dict,
    document_to_dict,
    hash_file,
    hash_tree,
    read_json,
    write_json,
)
from .structure import Document, build_documents, resolve_role

OEBPS = "OEBPS"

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
    "ingest": "read response files",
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
    "structure": ("blocks.json",),
    "audio": ("blocks.json", "documents.json"),
    "markup": ("blocks.json", "documents.json"),
    "overlays": ("blocks.json", "documents.json", "audio/manifest.json"),
    "package": ("documents.json", "audio/manifest.json", "overlays.json", OEBPS),
}

STEP_ARTIFACTS: dict[str, tuple[str, ...]] = {
    "ingest": ("blocks.json",),
    "structure": ("documents.json",),
    "audio": ("audio",),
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

    def __init__(self, config: EpubConfig, *, workdir: str | Path | None = None) -> None:
        self.config = config
        self.workdir = Path(workdir) if workdir else default_workdir(config)
        self.state = StateFile(self.workdir / "state.json")

    # -- inspection ---------------------------------------------------------

    def status(self) -> list[StepStatus]:
        records = self.state.load()
        statuses: list[StepStatus] = []
        blocker: str | None = None
        for name in STEPS:
            if blocker is not None:
                statuses.append(StepStatus(name, "pending", f"waiting for {blocker}"))
                continue
            status = self._step_status(name, records.get(name))
            statuses.append(status)
            if status.state != "done":
                blocker = name
        return statuses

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

        start = self._start_index(force=force, from_step=from_step)
        if stop_after is not None and STEPS.index(stop_after) < start:
            following = STEPS[STEPS.index(stop_after) + 1]
            log.info("stopped after %s: already done", stop_after)
            return self._result(stopped_after=stop_after, next_step=following)
        if start == len(STEPS):
            log.info("every step is up to date, nothing to do")
            return self._result()

        log.info(
            "build start: %s -> %s (from %s)",
            self.config.input.directory,
            self.config.packaging.output,
            STEPS[start],
        )

        for name in STEPS[start:]:
            self._run_step(name)
            if stop_after == name:
                following = STEPS[STEPS.index(name) + 1] if name != STEPS[-1] else None
                log.info("stopped after %s", name)
                return self._result(stopped_after=name, next_step=following)

        log.info("build finished: %s", self.config.packaging.output)
        result = self._result()
        if not self.config.pipeline.keep_artifacts:
            shutil.rmtree(self.workdir, ignore_errors=True)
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
            input_hash=self._input_hash(name),
            duration=time.monotonic() - started,
            outputs=outputs,
            summary=summary,
        )
        records = self.state.load()
        records[name] = record
        self.state.save(records)
        log.info("step %s: done in %.2fs", name, record.duration)

    def _record_failure(self, name: str, error: str, duration: float) -> None:
        records = self.state.load()
        records[name] = StepRecord(
            name=name,
            input_hash=self._input_hash(name),
            status="failed",
            duration=duration,
            error=error,
        )
        self.state.save(records)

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
        write_json(
            self.workdir / "blocks.json",
            {"version": STATE_VERSION, "blocks": [block_to_dict(b) for b in report.blocks]},
        )
        return (
            {"blocks": len(report.blocks), "warnings": list(report.warnings)},
            ["blocks.json"],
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
        blocks = self.blocks()
        documents = self.documents(blocks)
        rendered = {item.block.id for document in documents for item in document.items}
        store = AudioStore(
            self.config.audio.directory, extensions=self.config.audio.extensions
        )
        assets: dict[str, AudioAsset] = {}
        if self.config.overlay.enabled:
            for block in blocks:
                if block.audio is not None and block.id in rendered:
                    assets[block.id] = store.add(block.audio)

        for asset in store.assets:
            target = self.workdir / asset.href
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(asset.data)

        warnings: list[str] = []
        if self.config.overlay.enabled and not assets:
            warnings.append("no audio found: the EPUB is generated without media overlays")

        write_json(
            self.workdir / "audio" / "manifest.json",
            {
                "version": STATE_VERSION,
                "clips": [
                    {
                        "block": block_id,
                        "href": asset.href,
                        "filename": asset.filename,
                        "media_type": asset.media_type,
                        "duration": asset.duration,
                        "bytes": len(asset.data),
                    }
                    for block_id, asset in sorted(assets.items())
                ],
            },
        )
        return (
            {
                "clips": len(assets),
                "files": len(store.assets),
                "duration": sum(asset.duration for asset in store.assets),
                "warnings": warnings,
            },
            ["audio"],
        )

    def _step_markup(self) -> tuple[dict[str, Any], list[str]]:
        blocks = self.blocks()
        documents = self.documents(blocks)
        publication = self.publication(blocks)
        word_spans = (
            self.config.overlay.enabled and self.config.overlay.granularity == "word"
        )
        files = {
            "nav.xhtml": render_navigation(
                documents, publication=publication, config=self.config
            ),
            "styles/book.css": render_stylesheet(self.config),
        }
        for document in documents:
            files[document.href] = render_document(
                document,
                publication=publication,
                config=self.config,
                word_spans=word_spans,
            )
        for relative, text in files.items():
            target = self.workdir / OEBPS / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        return {"documents": len(documents)}, [OEBPS]

    def _step_overlays(self) -> tuple[dict[str, Any], list[str]]:
        documents = self.documents(self.blocks())
        assets = self.assets()
        overlays: dict[str, dict[str, Any]] = {}
        if self.config.overlay.enabled:
            for document in documents:
                pars = build_pars(document, assets, self.config)
                if not pars:
                    continue
                duration = sum(par.duration for par in pars)
                target = self.workdir / OEBPS / document.smil_href
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(
                    render_smil(document, pars, total_duration=duration),
                    encoding="utf-8",
                )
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
        clips = read_json(self.workdir / "audio" / "manifest.json")["clips"]
        warnings: list[str] = []

        entries: dict[str, bytes] = {
            "mimetype": MIMETYPE.encode("ascii"),
            "META-INF/container.xml": CONTAINER_XML.encode("utf-8"),
        }
        root = self.workdir / OEBPS
        for path in sorted(item for item in root.rglob("*") if item.is_file()):
            entries[f"{OEBPS}/{path.relative_to(root).as_posix()}"] = path.read_bytes()
        for clip in clips:
            entries[f"{OEBPS}/{clip['href']}"] = (self.workdir / clip["href"]).read_bytes()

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
            for index, clip in enumerate(clips, start=1)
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

    def blocks(self) -> list[Block]:
        payload = read_json(self.workdir / "blocks.json")
        return [block_from_dict(entry) for entry in payload["blocks"]]

    def documents(self, blocks: list[Block] | None = None) -> list[Document]:
        lookup = {block.id: block for block in (blocks or self.blocks())}
        payload = read_json(self.workdir / "documents.json")
        return [
            document_from_dict(entry, lookup) for entry in payload["documents"]
        ]

    def assets(self) -> dict[str, AudioAsset]:
        path = self.workdir / "audio" / "manifest.json"
        if not path.is_file():
            return {}
        assets: dict[str, AudioAsset] = {}
        for clip in read_json(path)["clips"]:
            assets[clip["block"]] = AudioAsset(
                filename=clip["filename"],
                href=clip["href"],
                media_type=clip["media_type"],
                data=b"",
                duration=clip["duration"],
            )
        return assets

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

    def _config_slice(self, name: str) -> str:
        values: dict[str, Any] = {}
        for key in STEP_CONFIG[name]:
            section, _, field_name = key.partition(".")
            data = getattr(self.config, section)
            values[key] = getattr(data, field_name) if field_name else asdict(data)
        return json.dumps(values, sort_keys=True, default=str)

    def _responses_hash(self) -> str:
        directory = Path(self.config.input.directory)
        digest = hashlib.sha256()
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
        records = self.state.load()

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
