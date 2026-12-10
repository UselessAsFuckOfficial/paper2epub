"""Rendering of XHTML content documents, the navigation document and the CSS."""

from __future__ import annotations

from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

from .config import EpubConfig
from .models import Block, Publication
from .structure import Document, Item, element_id, page_id, word_id

XHTML_HEADER = (
    '<?xml version="1.0" encoding="utf-8"?>\n'
    "<!DOCTYPE html>\n"
)


def _html_open(language: str) -> str:
    return (
        '<html xmlns="http://www.w3.org/1999/xhtml" '
        'xmlns:epub="http://www.idpf.org/2007/ops" '
        f'xml:lang={quoteattr(language)} lang={quoteattr(language)}>'
    )


def _render_text(block: Block, word_spans: bool) -> str:
    if not (word_spans and block.words):
        return escape(block.text)
    chunks: list[str] = []
    for index, word in enumerate(block.words):
        chunks.append(f'<span id="{word_id(block, index)}">{escape(word.text)}</span>')
        if word.trailing:
            chunks.append(escape(word.trailing))
    return "".join(chunks)


def _render_item(item: Item, word_spans: bool) -> str:
    role, block = item.role, item.block
    css = f' class={quoteattr(role.css_class)}' if role.css_class else ""
    return (
        f"<{role.tag} id={quoteattr(element_id(block))}{css}>"
        f"{_render_text(block, word_spans)}</{role.tag}>"
    )


def render_document(
    document: Document,
    *,
    publication: Publication,
    config: EpubConfig,
    word_spans: bool,
) -> str:
    body: list[str] = []
    previous_page: int | None = None
    for item in document.items:
        page = item.block.page
        if page > 0 and page != previous_page:
            body.append(
                f'<span class="pagebreak" epub:type="pagebreak" '
                f'id={quoteattr(page_id(page))} title={quoteattr(str(page))}/>'
            )
        body.append(_render_item(item, word_spans))
        previous_page = page if page > 0 else previous_page

    section_attrs = [
        f'epub:type={quoteattr(document.section_type)}',
        f'id="doc-{document.number}"',
    ]
    if document.section_type != "chapter":
        section_attrs.append(f'class={quoteattr(document.section_type)}')
    if document.title_item is not None:
        section_attrs.append(
            f"aria-labelledby={quoteattr(element_id(document.title_item.block))}"
        )

    body_type = "frontmatter" if document.section_type == "titlepage" else "bodymatter"
    return "".join(
        [
            XHTML_HEADER,
            _html_open(publication.language),
            "<head>",
            '<meta charset="utf-8"/>',
            f"<title>{escape(document.title)}</title>",
            '<link rel="stylesheet" type="text/css" href="../styles/book.css"/>',
            "</head>",
            f"<body epub:type={quoteattr(body_type)}>",
            f"<section {' '.join(section_attrs)}>",
            *body,
            "</section>",
            "</body>",
            "</html>",
            "\n",
        ]
    )


def render_navigation(
    documents: list[Document], *, publication: Publication, config: EpubConfig
) -> str:
    toc_entries: list[str] = []
    for document in documents:
        children = [
            item
            for item in document.items
            if item.role.is_heading and item is not document.title_item
        ]
        entry = (
            f'<li><a href={quoteattr(document.href)}>{escape(document.title)}</a>'
        )
        if children:
            nested = "".join(
                f'<li><a href={quoteattr(f"{document.href}#{element_id(item.block)}")}>'
                f"{escape(item.block.text.strip())}</a></li>"
                for item in children
            )
            entry += f"<ol>{nested}</ol>"
        toc_entries.append(entry + "</li>")

    nav_parts = [
        '<nav epub:type="toc" id="toc">',
        f"<h1>{escape(config.structure.nav_title)}</h1>",
        "<ol>",
        *toc_entries,
        "</ol>",
        "</nav>",
    ]

    start = next(
        (doc for doc in documents if doc.section_type != "titlepage"), documents[0]
    )
    nav_parts += [
        '<nav epub:type="landmarks" id="landmarks" hidden="hidden">',
        "<h2>Guide</h2>",
        "<ol>",
        f'<li><a epub:type="toc" href="nav.xhtml#toc">{escape(config.structure.nav_title)}</a></li>',
        f'<li><a epub:type="bodymatter" href={quoteattr(start.href)}>Start</a></li>',
        "</ol>",
        "</nav>",
    ]

    if config.packaging.include_page_list:
        pages = [
            f'<li><a href={quoteattr(f"{doc.href}#{page_id(page)}")}>{page}</a></li>'
            for doc in documents
            for page in doc.pages()
        ]
        if pages:
            nav_parts += [
                '<nav epub:type="page-list" id="page-list" hidden="hidden">',
                "<ol>",
                *pages,
                "</ol>",
                "</nav>",
            ]

    return "".join(
        [
            XHTML_HEADER,
            _html_open(publication.language),
            "<head>",
            '<meta charset="utf-8"/>',
            f"<title>{escape(config.structure.nav_title)}</title>",
            '<link rel="stylesheet" type="text/css" href="styles/book.css"/>',
            "</head>",
            "<body>",
            *nav_parts,
            "</body>",
            "</html>",
            "\n",
        ]
    )


def render_stylesheet(config: EpubConfig) -> str:
    style, overlay = config.style, config.overlay
    if style.css_file:
        base = _read_css(style.css_file)
    else:
        base = _default_stylesheet(config)
    rules = [
        base.rstrip(),
        "",
        "/* EPUB 3 media overlay highlighting */",
        f".{overlay.active_class} {{",
        f"  background-color: {overlay.highlight_color};",
        "  border-radius: 0.15em;",
        f"  box-shadow: 0 0 0 0.12em {overlay.highlight_color};",
        "}",
        f"body.{overlay.playback_active_class} {{",
        "  /* set by reading systems while narration is playing */",
        "}",
        "",
    ]
    return "\n".join(rules)


def _read_css(path: str) -> str:
    return Path(path).read_text(encoding="utf-8")


def _default_stylesheet(config: EpubConfig) -> str:
    style = config.style
    indent = (
        "p + p { text-indent: 1.3em; }"
        if style.indent_first_line
        else ""
    )
    return f"""@charset "utf-8";

html {{
  font-size: 100%;
}}

body {{
  font-family: {style.font_family};
  font-size: {style.font_size};
  line-height: {style.line_height};
  color: {style.text_color};
  background-color: {style.background_color};
  max-width: {style.max_width};
  margin: 0 auto;
  padding: 0 4%;
  text-align: {style.text_align};
  -webkit-hyphens: auto;
  hyphens: auto;
}}

h1, h2, h3, h4, h5, h6 {{
  font-family: {style.heading_font_family};
  font-weight: bold;
  line-height: 1.2;
  text-align: left;
  hyphens: none;
  margin: 1.8em 0 0.7em;
  page-break-after: avoid;
  break-after: avoid;
}}

h1 {{ font-size: 1.9em; }}
h2 {{ font-size: 1.5em; }}
h3 {{ font-size: 1.25em; }}
h4, h5, h6 {{ font-size: 1.05em; }}

p {{
  margin: 0 0 0.85em;
}}

{indent}

p.byline {{
  text-align: center;
  font-style: italic;
  margin-top: 1.4em;
  text-indent: 0;
}}

p.subtitle {{
  text-align: center;
  font-size: 1.15em;
  font-style: italic;
  text-indent: 0;
}}

.titlepage {{
  text-align: center;
}}

.titlepage h1 {{
  margin-top: 28%;
  text-align: center;
}}
"""
