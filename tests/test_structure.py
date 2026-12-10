import pytest

from paper2epub.config import EpubConfig
from paper2epub.models import Block
from paper2epub.structure import (
    Role,
    build_documents,
    element_id,
    resolve_role,
    word_id,
)


def block(**kwargs):
    defaults = {
        "id": "abc123",
        "kind": "paragraph",
        "text": "text",
        "transcript": "text",
        "page": 1,
        "order": 0,
        "start": 0.0,
        "duration": 1.0,
    }
    return Block(**{**defaults, **kwargs})


@pytest.fixture
def config():
    return EpubConfig()


def test_role_from_payload_heading_level(config):
    role = resolve_role(block(kind="other", heading_level=2), config.structure.block_types)
    assert role.is_heading and role.level == 2


def test_role_from_config_mapping(config):
    mapping = {"main_title": "heading:1", "improved_author_info": "byline", "watermark": "skip"}
    assert resolve_role(block(kind="main_title"), mapping) == Role("h1")
    assert resolve_role(block(kind="improved_author_info"), mapping) == Role("p", "byline")
    assert resolve_role(block(kind="watermark"), mapping).is_skip


def test_heading_level_is_clamped(config):
    mapping = {"x": "heading:99"}
    assert resolve_role(block(kind="x"), mapping).level == 6


def test_element_ids_are_valid_xml_names():
    assert element_id(block(id="6023575e98b1")) == "blk-6023575e98b1"
    assert element_id(block(id="6/1 x")) == "blk-6_1_x"
    assert element_id(block(id="")) == "blk-unknown"
    assert word_id(block(id="a1"), 3) == "blk-a1-w3"


def test_documents_split_on_level_one_headings(config):
    blocks = [
        block(id="t", kind="main_title", text="Book", heading_level=1),
        block(id="a", kind="improved_author_info", text="Author"),
        block(id="c1", kind="chapter_title", text="One", heading_level=1),
        block(id="p1", text="First paragraph"),
        block(id="c2", kind="chapter_title", text="Two", heading_level=1),
    ]
    documents = build_documents(blocks, config, book_title="Book")
    assert [document.title for document in documents] == ["Book", "One", "Two"]
    assert documents[0].section_type == "titlepage"
    assert documents[1].section_type == "chapter"
    assert [item.block.id for item in documents[1].items] == ["c1", "p1"]


def test_skipped_and_empty_blocks_are_dropped(config):
    blocks = [
        block(id="w", kind="watermark", text="Audio by Paper2Audio."),
        block(id="e", text="   "),
        block(id="k", text="Kept"),
    ]
    documents = build_documents(blocks, config)
    assert [item.block.id for item in documents[0].items] == ["k"]


def test_page_break_splitting(config):
    config.structure.split_on_page_break = True
    blocks = [block(id="a", text="A", page=1), block(id="b", text="B", page=2)]
    documents = build_documents(blocks, config, book_title="Book")
    assert len(documents) == 2
    assert documents[1].pages() == [2]


def test_pages_are_unique_and_ordered(config):
    blocks = [
        block(id="a", page=1),
        block(id="b", page=2),
        block(id="c", page=2),
        block(id="d", page=3),
    ]
    documents = build_documents(blocks, config)
    assert documents[0].pages() == [1, 2, 3]
