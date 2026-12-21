# AGENTS.md

## What this is
`paper2epub` turns Paper2Audio `responses/response_*.json` files into an EPUB 3 book
with Media Overlay (read-aloud) audio. Standard library only; `PyYAML` is optional.

## Layout
- `src/paper2epub/config.py` — typed config dataclasses, TOML/JSON/YAML loading, `--set` overrides, validation
- `src/paper2epub/models.py` — `Block`/`Word`/`AudioClip`, response parsing
- `src/paper2epub/ingest.py` — read the responses dir, dedupe, order, resolve durations
- `src/paper2epub/audio.py` — media-type sniffing, MP4 duration probing (mvhd/mdhd), content-addressed store
- `src/paper2epub/structure.py` — roles (skip/heading/paragraph) and document splitting
- `src/paper2epub/markup.py` — XHTML documents, nav, CSS
- `src/paper2epub/overlays.py` — SMIL media overlays
- `src/paper2epub/package.py` — OPF, container.xml, ZIP writing
- `src/paper2epub/builder.py` — public `build_epub()` entry point (delegates to the pipeline)
- `src/paper2epub/pipeline.py` — the six resumable steps, status and fingerprinting
- `src/paper2epub/store.py` — SQLite (`blocks.db`) holding blocks and clip bytes
- `src/paper2epub/manifest.py` — optional `manifest.json` (order, text, headings)
- `src/paper2epub/ingest.py` — reads response files, a manifest or an `items` table
- `src/paper2epub/state.py` — step records, input hashes, artifact (de)serialisation
- `src/paper2epub/parallel.py` — optional thread pool (`pipeline.workers`), order preserving
- `src/paper2epub/log.py` — rotating file logging (`configure_logging`, `get_logger`)
- `config/sample.epub.toml` — the committed config (a local `config/epub.toml` is git-ignored)
- `responses/` — sample input (3 blocks)
- `tests/` — unit tests plus a full structural validation of the produced EPUB

## Conventions
- Python 3.11+, `from __future__ import annotations`, dataclasses with `slots=True`.
- No runtime dependencies. Keep the MP4 probing and XML generation stdlib-only.
- All user-facing knobs go into `config/sample.epub.toml` **and** the dataclass in `config.py`;
  `validate()` in that module rejects nonsense.
- Keep output deterministic: sorted manifest order, content-addressed audio names,
  fixed ZIP timestamps when `packaging.reproducible` is true.
- Steps must stay restartable: read upstream artifacts from the work directory,
  write your own, and never depend on in-memory state from a previous step. When
  you add a config option, add it to the owning step's `STEP_CONFIG` entry, and
  if a step reads new block fields, add them to `STEP_BLOCK_FIELDS`. Fingerprint
  what a step consumes, never a whole upstream artifact, or unrelated edits will
  invalidate expensive work (that bug once re-extracted every clip when only a
  heading level changed).
- Audio lives in the `clips` table, keyed by sha256; never key a clip by block id
  (ids survive content edits) and never materialise `audio/` files again - the
  packaging step streams blobs from the database into the zip.
- Steps fingerprint blocks with SQL column projections (`STEP_BLOCK_FIELDS`), not
  by hashing `blocks.db` (it contains the clips, so its bytes change for reasons
  that have nothing to do with a step's inputs).
- Work-directory cleanup goes through `Pipeline.clean_workdir()`, never
  `shutil.rmtree(workdir)`: the work dir may be the output directory, so a plain
  rmtree deletes the book that was just built.
- `pipeline.resume = false` must stay a pure "no checkpoints" mode: no
  `status()` call, no `_input_hash`, no state writes. Keep step summaries in
  `_session` so `BuildResult` still reports counts and warnings.

## Commands
```bash
PYTHONPATH=src python -m paper2epub build      # build dist/book.epub
PYTHONPATH=src python -m paper2epub config     # dump effective config
PYTHONPATH=src python -m pytest -q
python tools/serve.py                      # serve dist/ on :12000 for manual testing
python -m ruff check src tests
```
