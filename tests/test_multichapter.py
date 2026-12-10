"""A multi-chapter book: document splitting, nested TOC, one overlay per document."""

import json
import xml.etree.ElementTree as ET
import zipfile

import pytest

from paper2epub.builder import build_epub
from paper2epub.config import load_config

NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "xhtml": "http://www.w3.org/1999/xhtml",
    "epub": "http://www.idpf.org/2007/ops",
}


def words(*tokens):
    return [
        {"text": text, "whitespace": " " if index < len(tokens) - 1 else "",
         "start_ts": 0.3 + index * 0.3, "end_ts": 0.55 + index * 0.3}
        for index, text in enumerate(tokens)
    ]


@pytest.fixture
def responses(tmp_path, root):
    template = json.loads((root / "responses" / "response_0000.json").read_text("utf-8"))
    blocks = [
        ("c1", "chapter_title", "One", 1, 0, 1, ("One",)),
        ("p1", "paragraph", "Hello there", 1, 1, None, ("Hello", "there")),
        ("s1", "section_title", "Part", 1, 2, 2, ("Part",)),
        ("p2", "paragraph", "More text", 2, 3, None, ("More", "text")),
        ("c2", "chapter_title", "Two", 3, 4, 1, ("Two",)),
        ("p3", "paragraph", "Last line", 3, 5, None, ("Last", "line")),
    ]
    directory = tmp_path / "responses"
    directory.mkdir()
    for number, (block_id, kind, text, page, index, heading, tokens) in enumerate(blocks):
        payload = json.loads(json.dumps(template))
        payload["blockId"] = block_id
        payload["metadata"].update(
            {
                "blockId": block_id,
                "type": kind,
                "transcript": text,
                "rawContent": text,
                "page": page,
                "index": index,
                "headingLevel": heading if heading else 100,
                "wordTimestampsNew": words(*tokens),
            }
        )
        (directory / f"response_{number:04d}.json").write_text(
            json.dumps(payload), encoding="utf-8"
        )
    return directory


@pytest.fixture
def built(responses, tmp_path, root):
    config = load_config(
        root / "config" / "sample.epub.toml",
        overrides=[
            f"input.directory={json.dumps(str(responses))}",
            f"packaging.output={json.dumps(str(tmp_path / 'multi.epub'))}",
        ],
    )
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        yield result, archive


def test_documents_are_split_per_chapter(built):
    result, _ = built
    assert result.documents == 2
    assert result.overlays == 2
    assert result.audio_files == 1  # the sample clip is reused for every block


def test_spine_and_overlays_per_document(built):
    _, archive = built
    package = ET.fromstring(archive.read("OEBPS/package.opf"))
    spine = [ref.get("idref") for ref in package.findall(".//opf:itemref", NS)]
    assert spine == ["nav", "doc-1", "doc-2"]
    overlays = {
        item.get("id"): item.get("media-overlay")
        for item in package.findall(".//opf:item", NS)
        if item.get("href", "").startswith("text/")
    }
    assert overlays == {"doc-1": "smil-1", "doc-2": "smil-2"}


def test_toc_is_nested_and_ordered(built):
    _, archive = built
    nav = ET.fromstring(archive.read("OEBPS/nav.xhtml"))
    toc = nav.find(".//xhtml:nav[@epub:type='toc']", NS)
    top = toc.find("xhtml:ol", NS).findall("xhtml:li", NS)
    assert [li.find("xhtml:a", NS).text for li in top] == ["One", "Two"]
    nested = top[0].findall(".//xhtml:li/xhtml:a", NS)
    assert [anchor.text for anchor in nested] == ["Part"]


def test_page_breaks_follow_the_page_field(built):
    _, archive = built
    first = archive.read("OEBPS/text/chapter-0001.xhtml").decode()
    second = archive.read("OEBPS/text/chapter-0002.xhtml").decode()
    assert first.count('epub:type="pagebreak"') == 2
    assert second.count('epub:type="pagebreak"') == 1


def test_second_chapter_has_its_own_overlay(built):
    _, archive = built
    smil = archive.read("OEBPS/overlays/chapter-0002.smil").decode()
    assert 'epub:textref="../text/chapter-0002.xhtml"' in smil
    assert smil.count("<par ") == 3  # heading + two words
