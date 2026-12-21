import base64
import json
import shutil
import zipfile
from pathlib import Path

import pytest

from paper2epub.builder import build_epub
from paper2epub.cli import _report, main
from paper2epub.config import ConfigError, load_config
from paper2epub.pipeline import BuildError, BuildResult, Pipeline, default_workdir
from paper2epub.state import STEPS


@pytest.fixture
def local(root, tmp_path):
    """A config whose responses live in tmp_path, so tests may edit them."""
    responses = tmp_path / "responses"
    shutil.copytree(root / "responses", responses)
    config = load_config(
        root / "config" / "sample.epub.toml",
        overrides=[
            f"input.directory={json.dumps(str(responses))}",
            f"packaging.output={json.dumps(str(tmp_path / 'book.epub'))}",
            "logging.enabled=false",
        ],
    )
    return config


def states(pipeline: Pipeline) -> dict[str, str]:
    return {status.name: status.state for status in pipeline.status()}


def test_workdir_defaults_next_to_the_output(local):
    output = Path(local.packaging.output)
    assert default_workdir(local) == output.parent / ".paper2epub"
    local.pipeline.workdir = "custom-work"
    assert default_workdir(local) == Path("custom-work")


def test_each_step_can_be_the_last_one(local):
    pipeline = Pipeline(local)
    for index, step in enumerate(STEPS):
        result = pipeline.run(stop_after=step)
        assert result.stopped_after == step
        current = states(pipeline)
        for done in STEPS[: index + 1]:
            assert current[done] == "done", (step, done)
        for later in STEPS[index + 1 :]:
            assert current[later] == "pending", (step, later)
        expected = STEPS[index + 1] if index + 1 < len(STEPS) else None
        assert result.next_step == expected


def test_resuming_reaches_the_same_epub(local):
    pipeline = Pipeline(local)
    pipeline.run(stop_after="audio")
    result = pipeline.run()

    assert result.output.is_file()
    assert result.stopped_after is None
    first = result.output.read_bytes()
    with zipfile.ZipFile(result.output) as archive:
        assert "OEBPS/package.opf" in archive.namelist()

    pipeline.run(force=True)
    assert result.output.read_bytes() == first


def test_resume_reports_what_is_already_done(local):
    pipeline = Pipeline(local)
    pipeline.run(stop_after="markup")

    statuses = pipeline.status()
    assert [status.name for status in statuses] == list(STEPS)
    assert [status.state for status in statuses] == [
        "done",
        "done",
        "done",
        "done",
        "pending",
        "pending",
    ]
    assert statuses[0].outputs == ["blocks.db"]
    assert statuses[3].duration is not None


def test_editing_a_response_makes_ingest_stale(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()

    path = tmp_path / "responses" / "response_0002.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["metadata"]["rawContent"] = "Audio by Paper2Audio!"
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert states(pipeline)["ingest"] == "stale"
    pipeline.run()
    assert all(state == "done" for state in states(pipeline).values())


def test_changing_a_config_option_only_reruns_the_affected_steps(local):
    pipeline = Pipeline(local)
    pipeline.run()

    local.overlay.granularity = "block"
    statuses = {status.name: status for status in pipeline.status()}
    assert statuses["ingest"].state == "done"
    assert statuses["structure"].state == "done"
    assert statuses["audio"].state == "done"
    assert statuses["markup"].state == "stale"
    assert statuses["overlays"].state == "stale"
    assert statuses["package"].state == "done"


def test_missing_artifact_is_detected(local):
    pipeline = Pipeline(local)
    pipeline.run()
    (pipeline.workdir / "blocks.db").unlink()

    status = pipeline.status()[0]
    assert status.state == "missing"
    assert "blocks.db" in status.detail


def test_deleted_output_is_rebuilt_by_the_package_step(local):
    pipeline = Pipeline(local)
    result = pipeline.run()
    result.output.unlink()

    assert states(pipeline)["package"] == "missing"
    pipeline.run()
    assert result.output.is_file()
    assert states(pipeline)["package"] == "done"


def test_a_failing_step_is_recorded(local, tmp_path):
    local.input.directory = str(tmp_path / "does-not-exist")
    pipeline = Pipeline(local)

    with pytest.raises(BuildError):
        pipeline.run()

    status = pipeline.status()[0]
    assert status.state == "failed"
    assert "does-not-exist" in status.detail


def test_force_reruns_every_step(local):
    pipeline = Pipeline(local)
    pipeline.run()
    (pipeline.workdir / "blocks.db").unlink()
    assert states(pipeline)["ingest"] == "missing"

    pipeline.run(force=True)
    assert all(state == "done" for state in states(pipeline).values())


def test_from_reruns_the_chosen_step(local):
    pipeline = Pipeline(local)
    pipeline.run()
    before = (pipeline.workdir / "documents.json").stat().st_mtime_ns

    result = pipeline.run(from_step="structure")
    assert result.stopped_after is None
    assert (pipeline.workdir / "documents.json").stat().st_mtime_ns >= before
    assert all(state == "done" for state in states(pipeline).values())


def test_stopping_after_a_finished_step_does_nothing(local):
    pipeline = Pipeline(local)
    pipeline.run()
    result = pipeline.run(stop_after="audio")

    assert result.stopped_after == "audio"
    assert result.next_step == "markup"
    assert all(state == "done" for state in states(pipeline).values())


def test_unknown_step_is_rejected(local):
    pipeline = Pipeline(local)
    with pytest.raises(BuildError, match="unknown step"):
        pipeline.run(stop_after="nope")
    with pytest.raises(BuildError, match="cannot come before"):
        pipeline.run(from_step="package", stop_after="audio")


def test_keep_artifacts_false_cleans_the_workdir(local):
    local.pipeline.keep_artifacts = False
    pipeline = Pipeline(local)
    result = pipeline.run()

    assert result.output.is_file()
    assert not pipeline.workdir.exists()


def test_second_build_is_a_no_op(local):
    first = build_epub(local)
    state_path = Path(local.packaging.output).parent / ".paper2epub" / "state.json"
    stamp = state_path.stat().st_mtime_ns

    second = build_epub(local)

    assert second.blocks == first.blocks == 3
    assert second.overlays == first.overlays == 1
    assert state_path.stat().st_mtime_ns == stamp


def test_cli_status_and_stop_after(local, root, tmp_path, capsys):
    args = [
        "-c",
        str(root / "config" / "sample.epub.toml"),
        "-r",
        str(tmp_path / "responses"),
        "-o",
        str(tmp_path / "book.epub"),
        "--workdir",
        str(tmp_path / "wd"),
    ]
    assert main(["build", *args, "--no-log", "--stop-after", "structure"]) == 0
    output = capsys.readouterr().out
    assert "stopped after structure" in output
    assert "next: audio" in output

    assert main(["status", *args]) == 0
    report = capsys.readouterr().out
    assert "work dir:" in report
    assert "structure  done" in report
    assert "audio      pending" in report
    assert "next: audio" in report

    assert main(["build", *args, "--no-log"]) == 0
    capsys.readouterr()
    assert main(["status", *args]) == 0
    assert "all steps are done" in capsys.readouterr().out


def test_a_heading_level_change_does_not_touch_audio(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()
    audio_index = pipeline.workdir / "audio.json"
    before = audio_index.read_bytes()

    path = tmp_path / "responses" / "response_0000.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["metadata"]["headingLevel"] = 3
    path.write_text(json.dumps(payload), encoding="utf-8")

    assert states(pipeline)["ingest"] == "stale"
    assert states(pipeline)["audio"] == "done"

    pipeline.run()
    assert states(pipeline)["audio"] == "done"
    assert audio_index.read_bytes() == before


def test_a_text_only_change_does_not_touch_audio(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()
    audio_index = pipeline.workdir / "audio.json"
    before = audio_index.read_bytes()

    path = tmp_path / "responses" / "response_0001.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["metadata"]["rawContent"] = "Thomas A. Gifford"
    path.write_text(json.dumps(payload), encoding="utf-8")

    pipeline.run()
    assert states(pipeline)["audio"] == "done"
    assert audio_index.read_bytes() == before


def test_the_database_holds_blocks_and_clip_bytes(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()

    store = pipeline.store()
    assert store.summary()["blocks"] == 3
    clips = store.clips()
    assert len(clips) == 3  # every clip in the responses, including the watermark
    assert len(pipeline.assets()) == 2  # but the book only indexes the rendered ones

    payload = json.loads((tmp_path / "responses" / "response_0000.json").read_text())
    expected = base64.b64decode(payload["audio_base64"])
    assert any(store.clip_bytes(sha) == expected for sha, *_rest in clips)


def test_identical_audio_is_stored_once(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()

    stored = pipeline.store().summary()["clips"]

    source = json.loads((tmp_path / "responses" / "response_0001.json").read_text())
    source["blockId"] = "copy-of-0001"
    source["metadata"]["blockId"] = "copy-of-0001"
    (tmp_path / "responses" / "response_0003.json").write_text(json.dumps(source))

    pipeline.run()
    summary = pipeline.state.load()["audio"].summary
    assert summary["clips"] == 3
    assert summary["files"] == 2
    assert pipeline.store().summary()["clips"] == stored  # same bytes, no new row


def test_deleting_the_audio_index_rebuilds_only_that_step(local):
    pipeline = Pipeline(local)
    pipeline.run()
    (pipeline.workdir / "audio.json").unlink()
    database = pipeline.workdir / "blocks.db"
    stamp = database.stat().st_ino

    assert states(pipeline)["audio"] == "missing"
    pipeline.run()
    assert states(pipeline)["audio"] == "done"
    assert database.stat().st_ino == stamp


def test_workdir_holding_the_output_keeps_the_book(local, tmp_path):
    dist = tmp_path / "dist"
    local.packaging.output = str(dist / "book.epub")
    local.pipeline.workdir = str(dist)
    local.pipeline.keep_artifacts = False

    result = Pipeline(local).run()

    assert result.output.is_file()
    assert [path.name for path in dist.iterdir()] == ["book.epub"]


def test_clean_workdir_spares_the_book_but_not_the_artifacts(local, tmp_path):
    dist = tmp_path / "dist"
    dist.mkdir()
    book = dist / "book.epub"
    book.write_text("previous build", encoding="utf-8")
    (dist / "blocks.db").write_text("cache", encoding="utf-8")
    (dist / "OEBPS").mkdir()
    local.packaging.output = str(book)
    local.pipeline.workdir = str(dist)

    Pipeline(local).clean_workdir()

    assert book.read_text(encoding="utf-8") == "previous build"
    assert not (dist / "blocks.db").exists()
    assert not (dist / "OEBPS").exists()


def test_report_survives_a_missing_output(tmp_path, capsys):
    result = BuildResult(
        output=tmp_path / "gone.epub",
        documents=1,
        blocks=3,
        narrated_blocks=3,
        audio_files=2,
        overlays=1,
        total_duration=1.9,
        warnings=[],
    )

    _report(result, quiet=False)

    assert "missing" in capsys.readouterr().out


def test_no_resume_runs_every_step_without_checkpoints(local):
    local.pipeline.resume = False
    pipeline = Pipeline(local)

    result = pipeline.run()

    assert result.blocks == 3
    assert result.output.is_file()
    assert not (pipeline.workdir / "state.json").exists()


def test_no_resume_ignores_existing_checkpoints(local, tmp_path):
    pipeline = Pipeline(local)
    pipeline.run()
    state = pipeline.workdir / "state.json"
    stamp = state.stat().st_mtime_ns

    path = tmp_path / "responses" / "response_0001.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["metadata"]["rawContent"] = "Someone Else"
    payload["metadata"]["wordTimestampsNew"] = []
    path.write_text(json.dumps(payload), encoding="utf-8")

    local.pipeline.resume = False
    result = Pipeline(local).run()

    assert state.stat().st_mtime_ns == stamp  # the old checkpoints are untouched
    with zipfile.ZipFile(result.output) as archive:
        page = archive.read("OEBPS/text/chapter-0001.xhtml").decode("utf-8")
    assert "Someone Else" in page


def test_clean_and_no_resume_flags(root, tmp_path, capsys):
    shutil.copytree(root / "responses", tmp_path / "responses")
    args = [
        "-c",
        str(root / "config" / "sample.epub.toml"),
        "-r",
        str(tmp_path / "responses"),
        "-o",
        str(tmp_path / "book.epub"),
    ]
    assert main(["build", *args, "--no-log"]) == 0

    workdir = tmp_path / ".paper2epub"
    stray = workdir / "leftover.txt"
    stray.write_text("from an earlier run", encoding="utf-8")

    capsys.readouterr()
    assert main(["build", *args, "--no-log", "--clean", "--no-resume"]) == 0

    assert not stray.exists()
    assert not (workdir / "state.json").exists()
    assert (tmp_path / "book.epub").is_file()
    assert "3 blocks" in capsys.readouterr().out


def test_force_rewrites_the_database(local):
    pipeline = Pipeline(local)
    pipeline.run()
    database = pipeline.workdir / "blocks.db"
    stamp = database.stat().st_ino

    pipeline.run(force=True)
    assert database.stat().st_ino != stamp
    assert pipeline.store().summary()["blocks"] == 3


def test_parallel_and_serial_builds_are_identical(local):
    serial = Pipeline(local, workers=1).run(force=True)
    expected = serial.output.read_bytes()
    parallel = Pipeline(local, workers=8).run(force=True)
    assert parallel.output.read_bytes() == expected


def test_negative_workers_are_rejected(tmp_path):
    path = tmp_path / "empty.toml"
    path.write_text("", encoding="utf-8")
    with pytest.raises(ConfigError, match="pipeline.workers"):
        load_config(path, overrides=["pipeline.workers=-1"])
