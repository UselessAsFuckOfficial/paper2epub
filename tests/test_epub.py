"""End-to-end checks on the produced EPUB container."""

import json
import posixpath
import xml.etree.ElementTree as ET
import zipfile

from paper2epub.audio import probe_duration
from paper2epub.builder import build_epub

OPF = "OEBPS/package.opf"
NS = {
    "opf": "http://www.idpf.org/2007/opf",
    "dc": "http://purl.org/dc/elements/1.1/",
    "xhtml": "http://www.w3.org/1999/xhtml",
    "smil": "http://www.w3.org/ns/SMIL",
    "epub": "http://www.idpf.org/2007/ops",
    "container": "urn:oasis:names:tc:opendocument:xmlns:container",
}


def parse(archive, name):
    return ET.fromstring(archive.read(name))


def resolve(base_entry, href):
    return posixpath.normpath(posixpath.join(posixpath.dirname(base_entry), href))


def ids_of(archive, name):
    return {
        element.get("id")
        for element in parse(archive, name).iter()
        if element.get("id")
    }


def test_mimetype_is_first_and_stored(built):
    _, archive = built
    first = archive.infolist()[0]
    assert first.filename == "mimetype"
    assert first.compress_type == zipfile.ZIP_STORED
    assert archive.read("mimetype") == b"application/epub+zip"


def test_container_points_to_an_existing_package(built):
    _, archive = built
    root = parse(archive, "META-INF/container.xml")
    rootfile = root.find(".//container:rootfile", NS)
    assert rootfile.get("media-type") == "application/oebps-package+xml"
    assert rootfile.get("full-path") in archive.namelist()


def test_package_document_metadata(built):
    _, archive = built
    package = parse(archive, OPF)
    assert package.get("version") == "3.0"
    identifier_id = package.get("unique-identifier")
    identifier = package.find(f".//dc:identifier[@id='{identifier_id}']", NS)
    assert identifier is not None and identifier.text.startswith("urn:uuid:")
    assert package.find(".//dc:title", NS).text == "The Assassini"
    assert package.find(".//dc:creator", NS).text == "Thomas Gifford"
    assert package.find(".//dc:language", NS).text == "en"
    modified = package.find(".//opf:meta[@property='dcterms:modified']", NS)
    assert modified is not None and modified.text.endswith("Z")


def test_media_overlay_metadata(built):
    _, archive = built
    package = parse(archive, OPF)
    properties = {
        meta.get("property"): meta.text
        for meta in package.findall(".//opf:meta", NS)
        if meta.get("refines") is None
    }
    assert properties["media:active-class"] == "-epub-media-overlay-active"
    assert properties["media:playback-active-class"] == "-epub-media-overlay-playing"
    assert properties["media:duration"].startswith("0:00:")
    refined = [
        meta for meta in package.findall(".//opf:meta", NS)
        if meta.get("property") == "media:duration" and meta.get("refines")
    ]
    assert [meta.get("refines") for meta in refined] == ["#smil-1"]


def test_manifest_and_spine_are_consistent(built):
    _, archive = built
    package = parse(archive, OPF)
    items = {item.get("id"): item for item in package.findall(".//opf:item", NS)}
    for item in items.values():
        assert f"OEBPS/{item.get('href')}" in archive.namelist(), item.get("href")
    spine = [ref.get("idref") for ref in package.findall(".//opf:itemref", NS)]
    assert set(spine) <= set(items)
    assert any(items[ref].get("media-overlay") for ref in spine if ref in items)


def test_every_content_document_is_well_formed(built):
    _, archive = built
    documents = [name for name in archive.namelist() if name.startswith("OEBPS/text/")]
    assert documents
    for name in documents:
        assert parse(archive, name).tag.endswith("html")


def test_navigation_document(built):
    _, archive = built
    nav = parse(archive, "OEBPS/nav.xhtml")
    toc = nav.find(".//xhtml:nav[@epub:type='toc']", NS)
    assert toc is not None
    links = [anchor.get("href") for anchor in toc.findall(".//xhtml:a", NS)]
    assert links == ["text/chapter-0001.xhtml"]


def test_page_list_targets_exist(built):
    _, archive = built
    nav = parse(archive, "OEBPS/nav.xhtml")
    page_list = nav.find(".//xhtml:nav[@epub:type='page-list']", NS)
    assert page_list is not None
    for anchor in page_list.findall(".//xhtml:a", NS):
        path, _, fragment = anchor.get("href").partition("#")
        assert fragment in ids_of(archive, f"OEBPS/{path}")


def test_media_overlays_resolve_text_and_audio(built):
    _, archive = built
    package = parse(archive, OPF)
    overlays = {
        item.get("media-overlay"): item.get("href")
        for item in package.findall(".//opf:item", NS)
        if item.get("media-overlay")
    }
    smil_ids = {
        item.get("id"): item.get("href")
        for item in package.findall(".//opf:item", NS)
        if item.get("media-type") == "application/smil+xml"
    }
    smil_hrefs = list(smil_ids.values())
    assert set(overlays) == set(smil_ids)

    for smil_href in smil_hrefs:
        entry = f"OEBPS/{smil_href}"
        root = parse(archive, entry)
        assert root.find("smil:body", NS).get(f"{{{NS['epub']}}}textref")
        pars = root.findall(".//smil:par", NS)
        assert pars
        for par in pars:
            text_src = par.find("smil:text", NS).get("src")
            audio_src = par.find("smil:audio", NS).get("src")
            text_entry = resolve(entry, text_src.partition("#")[0])
            fragment = text_src.partition("#")[2]
            assert fragment in ids_of(archive, text_entry)

            audio_entry = resolve(entry, audio_src)
            assert audio_entry in archive.namelist()
            duration = probe_duration(archive.read(audio_entry))
            begin = float(par.find("smil:audio", NS).get("clipBegin").rstrip("s"))
            end = float(par.find("smil:audio", NS).get("clipEnd").rstrip("s"))
            assert 0 <= begin < end <= duration + 1e-6


def test_word_level_text_is_split_into_spans(built):
    _, archive = built
    document = parse(archive, "OEBPS/text/chapter-0001.xhtml").find(".//xhtml:body", NS)
    spans = [
        span
        for span in document.findall(".//xhtml:span[@id]", NS)
        if span.get("class") != "pagebreak"
    ]
    assert [span.text for span in spans] == ["The", "Assassini", "Thomas", "Gifford"]


def test_skipped_blocks_do_not_reach_the_book(built):
    result, archive = built
    text = b"".join(
        archive.read(name) for name in archive.namelist() if name.endswith((".xhtml", ".smil"))
    ).decode("utf-8")
    assert "Paper2Audio" not in text
    assert result.narrated_blocks == 2
    assert result.audio_files == 2


def test_build_is_reproducible(config):
    first = build_epub(config)
    payload = first.output.read_bytes()
    second = build_epub(config)
    assert payload == second.output.read_bytes()


def test_text_only_build(config):
    config.overlay.enabled = False
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        names = archive.namelist()
        assert not [name for name in names if name.endswith(".smil")]
        assert not [name for name in names if name.startswith("OEBPS/audio/")]
        package = ET.fromstring(archive.read(OPF))
        assert not package.findall(".//opf:meta[@property='media:duration']", NS)
        document = archive.read("OEBPS/text/chapter-0001.xhtml").decode()
        assert "<span id=" not in document


def test_metadata_overrides(config):
    config.book.title = "Custom"
    config.book.authors = ["A. Writer"]
    config.book.series = "Saga"
    config.book.series_index = 2
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        package = ET.fromstring(archive.read(OPF))
        assert package.find(".//dc:title", NS).text == "Custom"
        assert package.find(".//dc:creator", NS).text == "A. Writer"
        collection = package.find(".//opf:meta[@property='belongs-to-collection']", NS)
        assert collection.text == "Saga"
        position = package.find(".//opf:meta[@property='group-position']", NS)
        assert position.text == "2"
        assert package.find(".//opf:meta[@property='title-type']", NS).text == "main"


def test_cli_builds_the_same_book(tmp_path, responses, root):
    from paper2epub.cli import main

    output = tmp_path / "cli.epub"
    code = main(
        [
            "build",
            "--config",
            str(root / "config" / "sample.epub.toml"),
            "--responses",
            str(responses),
            "--output",
            str(output),
            "--quiet",
        ]
    )
    assert code == 0
    assert zipfile.ZipFile(output).read("mimetype") == b"application/epub+zip"


def test_cli_reports_config_errors(tmp_path, root, capsys):
    from paper2epub.cli import main

    bad = tmp_path / "bad.toml"
    bad.write_text("[book]\nnope = 1\n", encoding="utf-8")
    assert main(["build", "--config", str(bad)]) == 2
    assert "unknown option" in capsys.readouterr().err


def test_cli_config_command_prints_effective_settings(root, capsys):
    from paper2epub.cli import main

    assert main(["config", "--config", str(root / "config" / "sample.epub.toml")]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["overlay"]["granularity"] == "word"
    assert payload["packaging"]["compression_level"] == 6


PNG_1PX = bytes.fromhex(
    "89504e470d0a1a0a0000000d494844520000000100000001080600000"
    "01f15c4890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)


def test_cover_image_is_declared(config, tmp_path):
    cover = tmp_path / "cover.png"
    cover.write_bytes(PNG_1PX)
    config.book.cover_image = str(cover)
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        package = ET.fromstring(archive.read(OPF))
        item = package.find(".//opf:item[@properties='cover-image']", NS)
        assert item is not None
        assert item.get("media-type") == "image/png"
        assert f"OEBPS/{item.get('href')}" in archive.namelist()


def test_missing_cover_image_warns(config, tmp_path):
    config.book.cover_image = str(tmp_path / "nope.jpg")
    result = build_epub(config)
    assert any("cover image" in warning for warning in result.warnings)


def test_custom_stylesheet_is_used(config, tmp_path):
    stylesheet = tmp_path / "custom.css"
    stylesheet.write_text("body { font-family: monospace; }", encoding="utf-8")
    config.style.css_file = str(stylesheet)
    result = build_epub(config)
    with zipfile.ZipFile(result.output) as archive:
        css = archive.read("OEBPS/styles/book.css").decode()
    assert "font-family: monospace" in css
    assert "-epub-media-overlay-active" in css
