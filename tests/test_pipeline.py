import json
import shutil
import zipfile
from pathlib import Path

import pytest

from paper2epub.builder import build_epub
from paper2epub.cli import main
from paper2epub.config import load_config
from paper2epub.pipeline import BuildError, Pipeline, default_workdir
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


def test_cache_dir_sets_where_the_default_workdir_lives(local, tmp_path):
    assert default_workdir(local) == Path(local.packaging.output).parent / ".paper2epub"
    local.pipeline.cache_dir = str(tmp_path / "cache")
    assert default_workdir(local) == tmp_path / "cache" / ".paper2epub"


def test_workdir_wins_over_cache_dir(local, tmp_path):
    local.pipeline.cache_dir = str(tmp_path / "cache")
    local.pipeline.workdir = str(tmp_path / "exact")
    assert default_workdir(local) == tmp_path / "exact"


def test_cache_dir_relocates_the_artifacts(local, tmp_path):
    local.pipeline.cache_dir = str(tmp_path / "cache")
    result = Pipeline(local).run()

    assert (tmp_path / "cache" / ".paper2epub" / "state.json").is_file()
    assert not (Path(local.packaging.output).parent / ".paper2epub").exists()
    assert result.output.is_file()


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
    assert statuses[0].outputs == ["blocks.json"]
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
    (pipeline.workdir / "blocks.json").unlink()

    status = pipeline.status()[0]
    assert status.state == "missing"
    assert "blocks.json" in status.detail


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
    (pipeline.workdir / "blocks.json").unlink()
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
    base = [
        "-c",
        str(root / "config" / "sample.epub.toml"),
        "-r",
        str(tmp_path / "responses"),
        "-o",
        str(tmp_path / "book.epub"),
    ]
    args = [*base, "--workdir", str(tmp_path / "wd")]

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

    assert main(["status", *base, "--cache-dir", str(tmp_path / "cache")]) == 0
    assert str(tmp_path / "cache" / ".paper2epub") in capsys.readouterr().out
