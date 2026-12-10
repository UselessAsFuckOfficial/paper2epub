"""Orchestration: response files in, finished EPUB out."""

from __future__ import annotations

import hashlib
import mimetypes
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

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
from .structure import build_documents, resolve_role

OEBPS = "OEBPS"

log = get_logger("builder")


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


def build_epub(config: EpubConfig) -> BuildResult:
    log.info("build start: %s", config.input.directory)
    report = load_blocks(config)
    warnings = list(report.warnings)
    blocks = report.blocks

    title = config.book.title.strip() or _derived_title(blocks, config)
    authors = [author for author in config.book.authors if author.strip()] or _derived_authors(
        blocks, config
    )
    cover = _load_cover(config.book.cover_image, warnings)
    publication = _publication(config, blocks, title, authors)

    documents = build_documents(blocks, config, book_title=publication.title)
    if not documents:
        raise BuildError("no renderable content: every block was skipped or empty")
    log.info("documents: %d", len(documents))
    store = AudioStore(config.audio.directory, extensions=config.audio.extensions)
    rendered = {item.block.id for document in documents for item in document.items}
    assets: dict[str, AudioAsset] = {}
    if config.overlay.enabled:
        for block in blocks:
            if block.audio is not None and block.id in rendered:
                asset = store.add(block.audio)
                assets[block.id] = asset
                log.debug("clip %s -> %s (%.3fs)", block.id, asset.href, asset.duration)
        if not assets:
            warnings.append("no audio found: the EPUB is generated without media overlays")

    entries: dict[str, bytes] = {
        "mimetype": MIMETYPE.encode("ascii"),
        "META-INF/container.xml": CONTAINER_XML.encode("utf-8"),
        f"{OEBPS}/nav.xhtml": render_navigation(
            documents, publication=publication, config=config
        ).encode("utf-8"),
        f"{OEBPS}/styles/book.css": render_stylesheet(config).encode("utf-8"),
    }

    manifest = [
        ManifestItem("nav", "nav.xhtml", "application/xhtml+xml", properties="nav"),
        ManifestItem("css", "styles/book.css", "text/css"),
    ]
    document_items: list[ManifestItem] = []
    overlay_items: list[ManifestItem] = []
    spine = [SpineItem("nav", linear=False)] if config.packaging.include_nav_in_spine else []
    overlay_durations: dict[str, float] = {}
    word_spans = config.overlay.enabled and config.overlay.granularity == "word"

    for document in documents:
        entries[f"{OEBPS}/{document.href}"] = render_document(
            document,
            publication=publication,
            config=config,
            word_spans=word_spans,
        ).encode("utf-8")
        item = ManifestItem(f"doc-{document.number}", document.href, "application/xhtml+xml")

        if config.overlay.enabled:
            pars = build_pars(document, assets, config)
            if pars:
                duration = sum(par.duration for par in pars)
                smil_id = f"smil-{document.number}"
                entries[f"{OEBPS}/{document.smil_href}"] = render_smil(
                    document, pars, total_duration=duration
                ).encode("utf-8")
                overlay_items.append(
                    ManifestItem(smil_id, document.smil_href, "application/smil+xml")
                )
                overlay_durations[smil_id] = duration
                item = replace(item, media_overlay=smil_id)

        document_items.append(item)
        spine.append(SpineItem(f"doc-{document.number}"))

    audio_items = [
        ManifestItem(f"audio-{index}", asset.href, asset.media_type)
        for index, asset in enumerate(store.assets, start=1)
    ]
    for asset in store.assets:
        entries[f"{OEBPS}/{asset.href}"] = asset.data

    manifest += document_items + overlay_items + audio_items
    if cover is not None:
        href, media_type, data = cover
        entries[f"{OEBPS}/{href}"] = data
        manifest.append(
            ManifestItem("cover-image", href, media_type, properties="cover-image")
        )

    total_duration = sum(overlay_durations.values())
    log.info(
        "overlays: %d, audio files: %d, narration: %.2fs",
        len(overlay_durations),
        len(store.assets),
        total_duration,
    )
    entries[f"{OEBPS}/package.opf"] = render_package_document(
        publication=publication,
        config=config,
        manifest=manifest,
        spine=spine,
        overlay_durations=overlay_durations,
        total_duration=total_duration,
        has_audio=bool(assets),
        has_pages=any(document.pages() for document in documents),
    ).encode("utf-8")

    _assert_manifest_complete(manifest, entries)
    output = write_epub(
        config.packaging.output,
        entries,
        compression_level=config.packaging.compression_level,
        store_extensions=config.packaging.store_extensions,
        reproducible=config.packaging.reproducible,
    )
    for warning in warnings:
        log.warning(warning)
    return BuildResult(
        output=output,
        documents=len(documents),
        blocks=len(blocks),
        narrated_blocks=len(assets),
        audio_files=len(store.assets),
        overlays=len(overlay_durations),
        total_duration=total_duration,
        warnings=warnings,
    )


def _publication(
    config: EpubConfig, blocks: list[Block], title: str, authors: list[str]
) -> Publication:
    book = config.book
    return Publication(
        title=title,
        language=book.language,
        identifier=book.identifier.strip() or _derived_identifier(blocks, title, authors),
        authors=tuple(authors),
        publisher=book.publisher,
        description=book.description,
        subjects=tuple(book.subjects),
        rights=book.rights,
        date=book.date,
        modified=book.modified.strip() or _modified_stamp(config),
        series=book.series,
        series_index=book.series_index,
        subtitle=book.subtitle.strip() or _derived_subtitle(blocks, config),
    )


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


def _assert_manifest_complete(manifest: list[ManifestItem], entries: dict[str, bytes]) -> None:
    missing = [
        item.href
        for item in manifest
        if f"{OEBPS}/{item.href}" not in entries
    ]
    if missing:
        raise BuildError(f"manifest references missing files: {', '.join(missing)}")
