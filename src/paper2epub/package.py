"""The EPUB 3 package document, container and the final ZIP container."""

from __future__ import annotations

import zipfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from .config import EpubConfig
from .log import get_logger
from .models import Publication
from .overlays import format_duration

MIMETYPE = "application/epub+zip"

CONTAINER_XML = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    '<container version="1.0" '
    'xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
    "  <rootfiles>\n"
    '    <rootfile full-path="OEBPS/package.opf" '
    'media-type="application/oebps-package+xml"/>\n'
    "  </rootfiles>\n"
    "</container>\n"
)

DEFAULT_SUMMARY = "Text with synchronized narration."


@dataclass(frozen=True, slots=True)
class ManifestItem:
    id: str
    href: str
    media_type: str
    properties: str = ""
    media_overlay: str = ""


@dataclass(frozen=True, slots=True)
class SpineItem:
    idref: str
    linear: bool = True


def _metadata_lines(
    publication: Publication, config: EpubConfig, *, has_audio: bool, has_pages: bool
) -> list[str]:
    lines = [f'<dc:identifier id="pub-id">{escape(publication.identifier)}</dc:identifier>']
    lines.append(f'<dc:title id="title">{escape(publication.title)}</dc:title>')
    lines.append('<meta refines="#title" property="title-type">main</meta>')
    if publication.subtitle:
        lines.append(f'<dc:title id="subtitle">{escape(publication.subtitle)}</dc:title>')
        lines.append('<meta refines="#subtitle" property="title-type">subtitle</meta>')
    lines.append(f"<dc:language>{escape(publication.language)}</dc:language>")

    for index, author in enumerate(publication.authors, start=1):
        ref = f"creator-{index}"
        lines.append(f'<dc:creator id="{ref}">{escape(author)}</dc:creator>')
        lines.append(
            f'<meta refines="#{ref}" property="role" scheme="marc:relators">aut</meta>'
        )

    if publication.publisher:
        lines.append(f"<dc:publisher>{escape(publication.publisher)}</dc:publisher>")
    if publication.date:
        lines.append(f"<dc:date>{escape(publication.date)}</dc:date>")
    if publication.rights:
        lines.append(f"<dc:rights>{escape(publication.rights)}</dc:rights>")
    if publication.description:
        lines.append(f"<dc:description>{escape(publication.description)}</dc:description>")
    for subject in publication.subjects:
        lines.append(f"<dc:subject>{escape(subject)}</dc:subject>")
    if publication.series:
        lines.append(
            '<meta property="belongs-to-collection" id="series">'
            f"{escape(publication.series)}</meta>"
        )
        lines.append('<meta refines="#series" property="collection-type">series</meta>')
        if publication.series_index is not None:
            position = f"{publication.series_index:g}"
            lines.append(f'<meta refines="#series" property="group-position">{position}</meta>')

    lines.append(
        f'<meta property="dcterms:modified">{escape(publication.modified)}</meta>'
    )
    if has_audio and config.overlay.enabled:
        lines.append(
            f'<meta property="media:active-class">'
            f"{escape(config.overlay.active_class)}</meta>"
        )
        lines.append(
            f'<meta property="media:playback-active-class">'
            f"{escape(config.overlay.playback_active_class)}</meta>"
        )
    if config.accessibility.include_metadata:
        lines.extend(_accessibility_lines(config, has_audio=has_audio, has_pages=has_pages))
    return lines


def _accessibility_lines(config: EpubConfig, *, has_audio: bool, has_pages: bool) -> list[str]:
    modes = ["textual", "auditory"] if has_audio else ["textual"]
    lines = [
        f'<meta property="schema:accessMode">{mode}</meta>' for mode in modes
    ]
    lines += [
        f'<meta property="schema:accessModeSufficient">{mode}</meta>' for mode in modes
    ]
    features = ["tableOfContents", "readingOrder", "structuralNavigation"]
    if has_audio and config.overlay.enabled:
        features.append("mediaOverlays")
    if has_pages:
        features.append("printPageNumbers")
    lines += [f'<meta property="schema:accessibilityFeature">{item}</meta>' for item in features]
    lines.append('<meta property="schema:accessibilityHazard">none</meta>')
    summary = config.accessibility.summary or (
        DEFAULT_SUMMARY if has_audio else "Text only."
    )
    lines.append(
        f'<meta property="schema:accessibilitySummary">{escape(summary)}</meta>'
    )
    return lines


def render_package_document(
    *,
    publication: Publication,
    config: EpubConfig,
    manifest: Iterable[ManifestItem],
    spine: Iterable[SpineItem],
    overlay_durations: Mapping[str, float],
    total_duration: float,
    has_audio: bool,
    has_pages: bool,
) -> str:
    metadata = _metadata_lines(
        publication, config, has_audio=has_audio, has_pages=has_pages
    )
    if overlay_durations:
        metadata.append(
            f'<meta property="media:duration">{format_duration(total_duration)}</meta>'
        )
        for item_id, duration in overlay_durations.items():
            metadata.append(
                f'<meta property="media:duration" refines="#{item_id}">'
                f"{format_duration(duration)}</meta>"
            )

    manifest_xml = []
    for item in manifest:
        attributes = [
            f'id="{item.id}"',
            f"href={quoteattr(item.href)}",
            f'media-type="{item.media_type}"',
        ]
        if item.properties:
            attributes.append(f'properties="{item.properties}"')
        if item.media_overlay:
            attributes.append(f'media-overlay="{item.media_overlay}"')
        manifest_xml.append(f"<item {' '.join(attributes)}/>")

    spine_xml = []
    for item in spine:
        linear = "" if item.linear else ' linear="no"'
        spine_xml.append(f'<itemref idref="{item.idref}"{linear}/>')

    return "".join(
        [
            '<?xml version="1.0" encoding="utf-8"?>\n',
            (
                '<package xmlns="http://www.idpf.org/2007/opf" '
                f'version="{config.packaging.epub_version}" '
                'unique-identifier="pub-id" '
                f'xml:lang={quoteattr(publication.language)}>'
            ),
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">',
            *metadata,
            "</metadata>",
            "<manifest>",
            *manifest_xml,
            "</manifest>",
            "<spine>",
            *spine_xml,
            "</spine>",
            "</package>",
            "\n",
        ]
    )


def write_epub(
    path: str | Path,
    entries: Mapping[str, bytes],
    *,
    compression_level: int = 6,
    store_extensions: Iterable[str] = (),
    reproducible: bool = True,
) -> Path:
    """Write ``entries`` as an EPUB container.

    The ``mimetype`` entry is always first and stored uncompressed, as the OCF
    specification requires. Media files are stored as well by default, because
    they are already compressed.
    """
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    stored = {extension.lower() for extension in store_extensions}
    timestamp = (1980, 1, 1, 0, 0, 0) if reproducible else None

    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        for name in _ordered_names(entries):
            data = entries[name]
            is_stored = name == "mimetype" or Path(name).suffix.lower() in stored
            info = zipfile.ZipInfo(name, date_time=timestamp or _now_tuple())
            info.compress_type = zipfile.ZIP_STORED if is_stored else zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            if is_stored:
                archive.writestr(info, data)
            else:
                archive.writestr(info, data, compresslevel=compression_level)

    get_logger("package").info(
        "wrote %s (%d entries, %.1f KiB)",
        destination,
        len(entries),
        destination.stat().st_size / 1024,
    )
    return destination


def _now_tuple() -> tuple[int, int, int, int, int, int]:
    import time

    return time.localtime()[:6]


def _ordered_names(entries: Mapping[str, bytes]) -> list[str]:
    head = [name for name in ("mimetype", "META-INF/container.xml") if name in entries]
    return head + sorted(name for name in entries if name not in head)
