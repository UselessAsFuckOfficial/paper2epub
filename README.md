# paper2epub

Builds an **EPUB 3** book with **read-aloud audio** (EPUB 3 Media Overlays) out of the
`response_*.json` files produced by Paper2Audio.

Each response file is one narrated block: a piece of text plus the audio that speaks it,
with word-level timestamps. `paper2epub` turns that pile of blocks into a normal EPUB —
chapters, navigation, page list, accessibility metadata — where tapping a sentence
highlights the words as they are spoken.

```
responses/response_0000.json ─┐
responses/response_0001.json ─┼─> paper2epub ─> dist/book.epub
responses/response_0002.json ─┘                 (EPUB 3 + SMIL overlays + AAC audio)
```

## Install

```bash
pip install -e .            # from the repository root
# or run without installing:
PYTHONPATH=src python -m paper2epub build
```

No runtime dependencies beyond Python 3.11+ (the standard library parses TOML, reads the
MP4 duration and writes the ZIP). `PyYAML` is optional, only for YAML config files.

## Quick start

```bash
paper2epub build                       # uses config/epub.toml, ./responses
paper2epub build -o dist/book.epub     # explicit output
paper2epub build --title "My Book" --author "Jane Doe" --author "John Roe"
paper2epub build --no-overlays         # text-only EPUB
paper2epub config                      # print the effective configuration as JSON
paper2epub status                      # which build steps are already done
```

The output opens in Thorium, Calibre, Apple Books, Kobo, Readium-based readers, etc.

## Input

Every `responses/response_*.json` holds a single object. Only these fields are used:

| Field | Use |
| --- | --- |
| `blockId` | stable identity; also the base of the XHTML/SMIL ids |
| `status` | anything other than `completed` is skipped |
| `audio_base64`, `contentType` | the narration clip (base64) and its media type |
| `metadata.type` | block kind, mapped to a heading/paragraph/skip role |
| `metadata.rawContent` / `metadata.transcript` | the text that is rendered |
| `metadata.page`, `metadata.index` | reading order and page-break markers |
| `metadata.itemDuration` | fallback duration when the container cannot be parsed |
| `metadata.headingLevel` | heading level `1`-`6`; `100` means "not a heading" |
| `metadata.wordTimestampsNew` | word offsets *inside that block's clip* |

Files are read in name order and sorted by `(page, index)`. Duplicate `blockId`s are
skipped with a warning; so are blocks whose text is empty.

## Configuration

Everything lives in **`config/epub.toml`** — one file, every knob, with comments. That
file is git-ignored: the committed [`config/sample.epub.toml`](config/sample.epub.toml)
is the template, and it is also used as-is when no local config exists. Unknown options
are rejected, so a typo fails loudly instead of silently falling back to a default.
Three ways to change a value, in increasing precedence:

1. copy the sample and edit it: `cp config/sample.epub.toml config/epub.toml`;
2. pass a different file with `-c other.toml` (`.json` and `.yaml` also work);
3. override one value on the command line: `--set packaging.compression_level=9`.

| Section | What it controls |
| --- | --- |
| `[input]` | where the response files are and which glob selects them |
| `[book]` | Dublin Core metadata: title, authors, language, identifier, publisher, subjects, rights, series, cover image, `dcterms:modified` |
| `[structure]` | how block types become headings/paragraphs, where documents are split, which text to render |
| `[structure.block_types]` | `type -> "heading[:N]" / "paragraph" / "skip" / "<css class>"` |
| `[overlay]` | media overlays: on/off, word or block granularity, highlight CSS class and colour |
| `[audio]` | audio folder inside the EPUB, media-type to extension map, duration source |
| `[packaging]` | output path, EPUB version, compression level, which extensions are stored uncompressed, reproducibility |
| `[style]` | typography knobs for the built-in stylesheet, or a complete replacement CSS file |
| `[accessibility]` | schema.org accessibility metadata and summary |
| `[pipeline]` | work directory for the resumable build steps |
| `[logging]` | progress log: file, level, rotation size and backup count |

A few notes on the less obvious ones:

- **`book.title` / `book.authors`** may stay empty; they are then derived from the blocks
  rendered as `heading:1` and `byline`.
- **`book.identifier`** may stay empty; a deterministic `urn:uuid` is derived from the
  content, so the same input always produces the same book.
- **`structure.text_source`** picks `rawContent` (`"raw"`) or `transcript`.
- **`overlay.granularity`** — `"word"` wraps every word in a `<span>` and emits one SMIL
  `par` per word; `"block"` emits one `par` per paragraph (smaller files, coarser
  highlighting). Blocks without word timestamps fall back to a whole-block clip when
  `overlay.block_fallback` is on.
- **`packaging.compression_level`** applies to text entries; audio and images listed in
  `packaging.store_extensions` are stored as-is because they are already compressed.
  `mimetype` is always first and always stored, as OCF requires.
- **`packaging.reproducible`** writes fixed ZIP timestamps, so rebuilding unchanged input
  produces byte-identical files.

## What ends up in the EPUB

```
mimetype                        (stored, first entry)
META-INF/container.xml
OEBPS/package.opf               metadata, manifest, spine, media:duration
OEBPS/nav.xhtml                 toc + landmarks + page-list
OEBPS/styles/book.css           generated or your own file + highlight rules
OEBPS/text/chapter-0001.xhtml   one document per chapter (split on headings)
OEBPS/overlays/chapter-0001.smil  one overlay per document
OEBPS/audio/<sha>.m4a           content-addressed clips, identical audio stored once
```

Generated details worth knowing:

- text is split into word `<span id=...>`s only when word-level overlays are enabled;
  the paragraph text is then rebuilt from `wordTimestampsNew` so highlights and audio
  always line up;
- `<span epub:type="pagebreak">` markers come from `metadata.page`, and feed the
  `page-list` navigation;
- the package document carries `media:active-class`, `media:playback-active-class`, a
  total `media:duration` and one `media:duration` per SMIL file;
- accessibility metadata (`schema:accessMode`, `accessibilityFeature`,
  `accessibilityHazard`, …) is emitted by default;
- block ids are sanitised into valid XML ids (`blk-<blockId>`).

## Input database

If you have the responses as a SQLite file instead of JSON files, point
`input.database` (or `--database`) at it and the files are not read at all:

```bash
paper2epub build --database library.db
```

The file needs an `items` table with these columns - the rest of your schema
(`visual_content`, `extracted_caption`, `audio_issues`, `cache_hit`,
`coalesced`) is ignored:

| column | used as |
| --- | --- |
| `id` | block id (unique; duplicates are skipped with a warning) |
| `item_index`, `page` | reading order (`page`, then `item_index`) |
| `type` | block kind (`main_title`, `text`, …) |
| `content` | the text |
| `heading_level` | 1-6 heading, anything else means body text |
| `status` | only `completed` items are used |
| `audio_base64`, `content_type` | the clip and its declared media type |
| `start_time`, `item_duration` | narration timing |
| `word_timestamps_new` | JSON array of `{text, whitespace, start_ts, end_ts}` |

Missing tables or columns are an error rather than a silent skip, and a row
with broken word-timing JSON is read without word-level overlays and reported.
`content` is the only text column, so it is what every `text_source` uses.

Building from a database and from the equivalent responses produces a
byte-identical EPUB (there is a test for it). The input database is fingerprinted
by size and mtime instead of content: hashing a multi-hundred-megabyte database
on every `status` call would cost more than the ingest it guards.

## Helper manifest

If Paper2Audio also writes a compact index next to the responses, drop it in as
`manifest.json` (or point `input.manifest` at it; `input.manifest = "none"`
ignores it). It is authoritative for block order, text and heading level, and it
may list blocks that have no response at all - those are rendered without
narration:

```json
{
  "schemaVersion": 1,
  "baseId": "1a35ca6c...",
  "blocks": [
    {"id": "6023575e...", "index": 0, "type": "main_title",
     "content": "The Assassini", "rawContent": "The Assassini",
     "page": 1, "headingLevel": 1, "noAudio": false},
    {"id": "4c83bd5b...", "index": 3, "type": "text",
     "content": "Dedication", "rawContent": "Dedication", "page": 1, "noAudio": false}
  ]
}
```

- `content` is used when `structure.text_source` is not `raw`; `rawContent` when
  it is; `transcript` keeps the response's transcript (the manifest has none).
- `headingLevel` (1-6) overrides the response, so a level can be corrected
  without touching the audio - the database and the clip index stay untouched.
- `noAudio: true` drops the clip and renders the block as plain text.
- blocks in the manifest without a response are rendered text-only; responses
  missing from the manifest are appended at the end with a warning.
- a bad `schemaVersion`, a missing `id` or a duplicate `id` is an error, not a
  silent skip. Editing the manifest marks `ingest` stale.

## Resumable builds

The build is six steps, and each one checkpoints its output in a work directory
(`<output dir>/.paper2epub` by default, git-ignored). That makes it
interruptible: stop after any step, come back later, and the next run starts at
the first step that is not finished.

| # | step | reads | writes |
| --- | --- | --- | --- |
| 1 | `ingest` | `responses/*.json`, a manifest, or an input database | `blocks.db` |
| 2 | `structure` | `blocks.db` | `documents.json` |
| 3 | `audio` | blocks + documents | `audio.json` (clip index) |
| 4 | `markup` | blocks + documents | `OEBPS/text/*.xhtml`, `nav.xhtml`, `book.css` |
| 5 | `overlays` | + clip index | `OEBPS/overlays/*.smil`, `overlays.json` |
| 6 | `package` | `OEBPS` + clip index | the finished `.epub` |

Everything the responses contained lands in one SQLite file, `blocks.db`: block
text, word timings and the clip bytes themselves. Clips are keyed by `sha256`,
so identical audio is stored once, the packaging step reads the bytes straight
out of the database, and the work directory stays small - no directory of
hundreds of audio files, no copy of the audio inside a JSON blob. A 600-clip
book (174 MB of responses) builds in 1.3 s instead of 2.5 s, peaks at 124 MB of
memory instead of 382 MB, and occupies 75 MB in 9 files instead of 174 MB in
609. `sqlite3 blocks.db` is a fine way to poke at a build.

### When you do not want a cache

| what | setting | flag |
| --- | --- | --- |
| ignore checkpoints: run every step, write no state | `pipeline.resume = false` | `--no-resume` |
| delete the work directory before building | - | `--clean` |
| delete the work directory after a successful build | `pipeline.keep_artifacts = false` | - |

```bash
paper2epub build --clean --no-resume   # the "start from nothing" button
paper2epub build --clean               # wipe, then resume as usual
```

Neither `--clean` nor `keep_artifacts = false` ever deletes the EPUB itself, even
when `pipeline.workdir` is the output directory (a plain `rm -rf` on the work
directory would take the book with it).

`--no-resume` is not a speed-up: a warm build that finds every step up to date
costs about 20 ms on a 93 MB input database, because the database is
fingerprinted by size and mtime instead of being hashed. What it buys is
certainty - no state is read and none is written, so `status` reports every step
as pending afterwards and the next ordinary build starts from scratch.

```bash
paper2epub status                     # what is done, stale, pending or failed
paper2epub build --stop-after audio   # run the first three steps, then stop
paper2epub build                      # resume at markup
paper2epub build --from overlays      # redo overlays and everything after it
paper2epub build --force              # ignore every checkpoint
```

`status` is what tells you where you left off:

```
work dir: dist/.paper2epub
step       state       time  artifacts
ingest     done       0.02s  blocks.db
structure  done       0.00s  documents.json
audio      done       0.03s  audio
markup     pending        -  -
overlays   pending        -  -
package    pending        -  -

next: markup - run `paper2epub build` to continue
```

A step counts as `done` only while its inputs are unchanged. Each checkpoint
fingerprints just the fields it consumes rather than the whole upstream file, so
a change re-runs the smallest set of steps:

| edit | re-runs |
| --- | --- |
| a block's text or heading level | `ingest`, `structure`, `markup`, `overlays`, `package` |
| a block's audio | `ingest`, `audio`, `overlays`, `package` - and only the changed clip is decoded |
| `overlay.granularity` | `markup`, `overlays`, `package` |
| `packaging.compression_level` | `package` |

Audio files are content-addressed (`audio/<sha256[:16]>.m4a`), so the same bytes
are stored once and never rewritten. Editing the text around a clip leaves the
file untouched, two blocks with identical audio share a file, and the audio step
reuses whatever is already on disk instead of decoding it again.

A build re-checks every step after its predecessors have run, so a step reported
as `done` by `status` may still re-run if an earlier step turns out to produce
different output. The decision is made on the artifacts, not on the order.

- deleting an artifact reports `missing`; deleting only the `.epub` re-runs
  `package`;
- a crash or error is recorded as `failed` with its message, and the next build
  retries that step.

`[pipeline] workdir` puts the checkpoints elsewhere; `keep_artifacts = false`
deletes them after a successful build.

### Parallelism

`[pipeline] workers` (or `--workers`) fans the per-document rendering and the
per-clip extraction out to a `ThreadPoolExecutor`. It defaults to `0`, serial,
because threads do not pay for this workload on a local disk:

| workload | 1 worker | 4 workers | 8 workers |
| --- | --- | --- | --- |
| render 60 documents | 73 ms | 77 ms | 79 ms |
| extract 120 clips x 150 KB | 184 ms | 175 ms | 177 ms |

Rendering is CPU-bound Python, so the GIL cancels any gain; extraction is only
just I/O-bound enough to break even. Raise `workers` when the work directory is
on slow or network storage, where overlapping writes do help. The output is
identical either way: results are collected in input order and clips are
content-addressed.

## Progress log

Every build writes a rotating log so you can see what happened afterwards. The
default is `logs/paper2epub.log`, 256 KiB per file with three rotations (~1 MiB
total, bounded by `[logging] max_bytes` and `backups`). The log path is printed
at the end of each build.

```bash
paper2epub build                    # writes logs/paper2epub.log
paper2epub build -v                 # same file at DEBUG, mirrored to stderr
paper2epub build --log-file /tmp/x.log
paper2epub build --no-log           # no file at all
```

A log line looks like this:

```
2026-12-10T23:28:53 INFO     paper2epub.ingest: blocks: 3 usable from 3 file(s), 0 warning(s)
2026-12-10T23:28:53 INFO     paper2epub.builder: overlays: 1, audio files: 2, narration: 1.92s
2026-12-10T23:28:53 INFO     paper2epub.package: wrote dist/book.epub (9 entries, 10.9 KiB)
```

From the library nothing is logged unless you ask for it:

```python
from paper2epub import configure_logging, load_config

config = load_config("config/sample.epub.toml")
configure_logging(config.logging)          # or LogConfig(enabled=False)
```

## Library use

```python
from paper2epub import build_epub, load_config

config = load_config("config/sample.epub.toml", overrides=["overlay.granularity=block"])
result = build_epub(config)
print(result.output, result.documents, result.overlays, result.total_duration)
for warning in result.warnings:
    print("warning:", warning)
```

## Development

```bash
pip install -e ".[dev]"
pytest                     # 70+ tests, including a full EPUB structural validation
ruff check src tests

# hand the built book to a browser (correct content types for .epub/.smil)
python tools/serve.py                      # http://localhost:12000 serving dist/
python tools/serve.py --port 12001
```

The end-to-end tests unzip the produced book and assert the invariants a reader relies
on: `mimetype` first and stored, container → package resolution, manifest/spine
consistency, every SMIL `text` reference resolving to an existing XHTML id, every clip
inside its audio file's duration, page-list targets existing, and byte-identical
rebuilds.

## Limits

- One block per response file; `responses/` is the input (plus an optional
  `manifest.json`). Alternatively `input.database` replaces both with a single
  SQLite file - see below.
- Text is taken verbatim from `rawContent`/`transcript` (XML-escaped, never interpreted
  as markup).
- Media overlays are word- or block-granular; nested `par` escalation is not emitted.
- Only core media types are expected for audio (`audio/mp4`, `audio/mpeg`, `audio/ogg`,
  `audio/wav`); anything else is embedded with its own media type and may not play.
