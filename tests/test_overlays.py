import pytest

from paper2epub.audio import AudioAsset
from paper2epub.config import EpubConfig
from paper2epub.models import AudioClip, Block, Word
from paper2epub.overlays import build_pars, format_clock, format_duration, render_smil
from paper2epub.structure import build_documents, element_id, word_id

DURATION = 2.0


def make_block(words, *, block_id="b1", duration=DURATION):
    return Block(
        id=block_id,
        kind="paragraph",
        text=" ".join(word.text for word in words) or "text",
        transcript="",
        page=1,
        order=0,
        start=0.0,
        duration=duration,
        words=tuple(words),
        audio=AudioClip(data=b"payload", media_type="audio/mp4", duration=duration),
    )


def make_asset(block, duration=DURATION):
    return AudioAsset(
        filename="a.m4a",
        href="audio/a.m4a",
        media_type="audio/mp4",
        data=block.audio.data,
        duration=duration,
    )


def build(block, config=None):
    config = config or EpubConfig()
    documents = build_documents([block], config, book_title="Book")
    return documents[0], config


def test_word_granularity_produces_one_par_per_word():
    block = make_block([Word("Hello", " ", 0.25, 0.75), Word("world", "", 0.75, 1.25)])
    document, config = build(block)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    assert [(par.text_id, par.begin, par.end) for par in pars] == [
        (word_id(block, 0), 0.25, 0.75),
        (word_id(block, 1), 0.75, 1.25),
    ]
    assert all(par.audio_href == "audio/a.m4a" for par in pars)


def test_clips_are_clamped_to_the_audio_duration():
    block = make_block([Word("late", "", 1.5, 9.0), Word("negative", "", -2.0, 0.5)])
    document, config = build(block)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    assert [(par.begin, par.end) for par in pars] == [(1.5, DURATION), (0.0, 0.5)]


def test_zero_length_words_are_dropped():
    block = make_block([Word("a", " ", 0.5, 0.5), Word("b", "", 0.5, 1.0)])
    document, config = build(block)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    assert [par.text_id for par in pars] == [word_id(block, 1)]


def test_block_granularity_uses_the_whole_clip():
    block = make_block([Word("Hello", " ", 0.25, 0.75)])
    config = EpubConfig()
    config.overlay.granularity = "block"
    document, _ = build(block, config)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    assert [(pars[0].text_id, pars[0].begin, pars[0].end)] == [
        (element_id(block), 0.0, DURATION)
    ]


def test_blocks_without_words_fall_back_to_the_paragraph():
    block = make_block([])
    document, config = build(block)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    assert [(pars[0].text_id, pars[0].begin, pars[0].end)] == [
        (element_id(block), 0.0, DURATION)
    ]


def test_blocks_without_audio_are_ignored():
    block = make_block([Word("Hello", "", 0.0, 1.0)])
    document, config = build(block)
    assert build_pars(document, {}, config) == []


def test_audio_without_duration_is_ignored():
    block = make_block([Word("Hello", "", 0.0, 1.0)])
    document, config = build(block)
    assert build_pars(document, {block.id: make_asset(block, duration=0.0)}, config) == []


def test_smil_document_structure():
    block = make_block([Word("Hello", " ", 0.25, 0.75), Word("world", "", 0.75, 1.25)])
    document, config = build(block)
    pars = build_pars(document, {block.id: make_asset(block)}, config)
    smil = render_smil(document, pars, total_duration=1.0)
    assert 'version="3.0"' in smil
    assert 'epub:textref="../text/chapter-0001.xhtml"' in smil
    assert '<meta property="media:duration">0:00:01.000</meta>' in smil
    assert smil.count("<par ") == 2
    assert 'clipBegin="0.250s"' in smil
    assert f'src="../text/chapter-0001.xhtml#{word_id(block, 0)}"' in smil
    assert 'src="../audio/a.m4a"' in smil


@pytest.mark.parametrize(
    ("seconds", "expected"),
    [(0.0, "0:00:00.000"), (1.925, "0:00:01.925"), (3661.5, "1:01:01.500")],
)
def test_duration_formatting(seconds, expected):
    assert format_duration(seconds) == expected


def test_clock_formatting():
    assert format_clock(0.375) == "0.375s"
    assert format_clock(-1) == "0.000s"
