"""Grouping ordered blocks into content documents, and resolving block roles."""

from __future__ import annotations

from dataclasses import dataclass, field

from .config import EpubConfig
from .log import get_logger

log = get_logger("structure")
from .models import Block


@dataclass(frozen=True, slots=True)
class Role:
    """How a block is rendered: skipped, a heading level, or a paragraph class."""

    tag: str = "p"
    css_class: str = ""

    @property
    def is_skip(self) -> bool:
        return self.tag == "skip"

    @property
    def is_heading(self) -> bool:
        return len(self.tag) == 2 and self.tag[0] == "h" and self.tag[1].isdigit()

    @property
    def level(self) -> int:
        return int(self.tag[1]) if self.is_heading else 0


SKIP = Role("skip")


def resolve_role(block: Block, block_types: dict[str, str]) -> Role:
    """Map ``[structure.block_types]`` onto a rendering role.

    ``heading[:N]`` forces a heading (level from the config, else from the
    payload), ``skip`` drops the block, ``paragraph``/``p`` is a plain paragraph
    and any other word becomes the CSS class of a paragraph.
    """
    spec = block_types.get(block.kind, "").strip().lower()
    if spec == "skip":
        return SKIP
    if spec.startswith("heading"):
        _, _, explicit = spec.partition(":")
        level = int(explicit) if explicit.strip().isdigit() else (block.heading_level or 1)
        return Role(f"h{min(6, max(1, level))}")
    if spec in {"", "paragraph", "p"}:
        return Role(f"h{block.heading_level}") if block.heading_level else Role("p")
    return Role("p", css_class=spec)


def element_id(block: Block) -> str:
    """XML id for a block, derived from its (stable) block id."""
    safe = "".join(ch if ch.isalnum() or ch in "_-" else "_" for ch in block.id)
    return f"blk-{safe or 'unknown'}"


def word_id(block: Block, index: int) -> str:
    return f"{element_id(block)}-w{index}"


def page_id(page: int) -> str:
    return f"page-{page}"


@dataclass(frozen=True, slots=True)
class Item:
    block: Block
    role: Role


@dataclass(slots=True)
class Document:
    number: int
    title: str
    items: list[Item] = field(default_factory=list)
    title_item: Item | None = None
    section_type: str = "chapter"

    @property
    def filename(self) -> str:
        return f"chapter-{self.number:04d}.xhtml"

    @property
    def href(self) -> str:
        return f"text/{self.filename}"

    @property
    def smil_filename(self) -> str:
        return f"chapter-{self.number:04d}.smil"

    @property
    def smil_href(self) -> str:
        return f"overlays/{self.smil_filename}"

    def pages(self) -> list[int]:
        seen: dict[int, None] = {}
        for item in self.items:
            if item.block.page > 0:
                seen.setdefault(item.block.page, None)
        return list(seen)


def build_documents(
    blocks: list[Block], config: EpubConfig, *, book_title: str = "Untitled"
) -> list[Document]:
    items: list[Item] = []
    for block in blocks:
        role = resolve_role(block, config.structure.block_types)
        if role.is_skip:
            continue
        if config.structure.skip_empty and not block.text.strip():
            continue
        items.append(Item(block=block, role=role))

    documents: list[Document] = []
    previous_page: int | None = None
    for item in items:
        starts_document = (
            not documents
            or (item.role.is_heading and item.role.level <= config.structure.split_heading_level)
            or (
                config.structure.split_on_page_break
                and previous_page is not None
                and item.block.page != previous_page
            )
        )
        if starts_document:
            documents.append(Document(number=len(documents) + 1, title=""))
        documents[-1].items.append(item)
        previous_page = item.block.page

    for document in documents:
        _finalise(document, book_title)
        log.debug(
            "document %d: %d block(s), title %r",
            document.number,
            len(document.items),
            document.title,
        )
    return documents


def _finalise(document: Document, book_title: str) -> None:
    first = document.items[0]
    if first.role.is_heading:
        document.title_item = first
        document.title = first.block.text.strip() or f"Section {document.number}"
    else:
        document.title = book_title if document.number == 1 else f"Section {document.number}"

    bylines = {"byline", "author", "credit", "subtitle"}
    is_title_page = document.number == 1 and all(
        (item.role.is_heading and item.role.level == 1) or item.role.css_class in bylines
        for item in document.items
    )
    document.section_type = "titlepage" if is_title_page else "chapter"
