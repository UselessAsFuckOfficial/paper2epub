"""EPUB 3 Media Overlays: the SMIL documents that sync text with narration."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from xml.sax.saxutils import quoteattr

from .audio import AudioAsset
from .config import EpubConfig
from .models import Block
from .structure import Document, element_id, word_id

MIN_CLIP_SECONDS = 0.02


def format_clock(seconds: float) -> str:
    """Format seconds as an SMIL/EPUB clock value, e.g. ``0.375s``."""
    return f"{max(0.0, seconds):.3f}s"


def format_duration(seconds: float) -> str:
    """Format seconds as ``h:mm:ss.mmm`` for ``media:duration`` metadata."""
    total = max(0.0, seconds)
    hours, remainder = divmod(int(total), 3600)
    minutes, secs = divmod(remainder, 60)
    millis = round((total - int(total)) * 1000)
    if millis == 1000:
        secs, millis = secs + 1, 0
    return f"{hours}:{minutes:02d}:{secs:02d}.{millis:03d}"


@dataclass(frozen=True, slots=True)
class Par:
    text_id: str
    audio_href: str
    begin: float
    end: float

    @property
    def duration(self) -> float:
        return max(0.0, self.end - self.begin)


def build_pars(
    document: Document,
    assets: Mapping[str, AudioAsset],
    config: EpubConfig,
) -> list[Par]:
    """Turn a document's blocks into SMIL ``par`` entries in reading order."""
    pars: list[Par] = []
    for item in document.items:
        block = item.block
        asset = assets.get(block.id)
        if asset is None or asset.duration <= 0:
            continue

        if config.overlay.granularity == "word" and block.words:
            word_pars = _word_pars(block, asset)
            if word_pars:
                pars.extend(word_pars)
                continue
            if not config.overlay.block_fallback:
                continue
        pars.append(
            Par(
                text_id=element_id(block),
                audio_href=asset.href,
                begin=0.0,
                end=asset.duration,
            )
        )
    return pars


def _word_pars(block: Block, asset: AudioAsset) -> list[Par]:
    pars: list[Par] = []
    for index, word in enumerate(block.words):
        begin = min(max(0.0, word.start), asset.duration)
        end = min(max(0.0, word.end), asset.duration)
        if end - begin < MIN_CLIP_SECONDS:
            continue
        pars.append(
            Par(
                text_id=word_id(block, index),
                audio_href=asset.href,
                begin=begin,
                end=end,
            )
        )
    return pars


def render_smil(document: Document, pars: list[Par], *, total_duration: float) -> str:
    body = "".join(
        f"<par id={quoteattr(f'par-{index:04d}')}>"
        f"<text src={quoteattr(f'../{document.href}#{par.text_id}')}/>"
        f"<audio src={quoteattr(f'../{par.audio_href}')} "
        f"clipBegin={quoteattr(format_clock(par.begin))} "
        f"clipEnd={quoteattr(format_clock(par.end))}/>"
        "</par>"
        for index, par in enumerate(pars, start=1)
    )
    return "".join(
        [
            '<?xml version="1.0" encoding="utf-8"?>\n',
            (
                '<smil xmlns="http://www.w3.org/ns/SMIL" '
                'xmlns:epub="http://www.idpf.org/2007/ops" version="3.0">'
            ),
            "<head>",
            f'<meta property="media:duration">{format_duration(total_duration)}</meta>',
            "</head>",
            f"<body epub:textref={quoteattr(f'../{document.href}')}>",
            body,
            "</body>",
            "</smil>",
            "\n",
        ]
    )
