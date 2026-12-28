"""scripts/upgrade.py: nothing untested reaches a deployment, and it can go back."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parent.parent / "scripts" / "upgrade.py"
_spec = importlib.util.spec_from_file_location("upgrade", _PATH)
up = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(up)
JOB = up.own_job()


def run(name, conclusion):
    return {"name": name, "conclusion": conclusion}


@pytest.fixture
def deployed(tmp_path, monkeypatch):
    """A clone one commit behind its origin; returns (clone, commit function)."""
    for k, v in {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
                 "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com",
                 "GIT_CONFIG_GLOBAL": str(tmp_path / "none"), "GIT_CONFIG_NOSYSTEM": "1"}.items():
        monkeypatch.setenv(k, v)
    src, clone = tmp_path / "src", tmp_path / "clone"

    def git(where, *a):
        return subprocess.run(["git", *a], cwd=where, check=True, text=True,
                              stdout=subprocess.PIPE).stdout.strip()

    def commit(text):
        (src / "f").write_text(text)
        git(src, "add", "f")
        git(src, "commit", "-q", "-m", text)
        return git(src, "rev-parse", "HEAD")
    src.mkdir()
    git(src, "init", "-q", "-b", "main")
    commit("one")
    git(tmp_path, "clone", "-q", str(src), str(clone))
    monkeypatch.setattr(up, "ROOT", clone)
    monkeypatch.setattr(up, "install", lambda: None)
    monkeypatch.setattr(up, "check_runs", lambda sha: [run(JOB, "success")])
    return clone, commit


def text(clone):
    return (clone / "f").read_text()


def test_upgrade_then_back_then_forward(deployed):
    clone, commit = deployed
    commit("two")
    assert up.main([]) == 0 and text(clone) == "two"
    assert up.main(["--back"]) == 0 and text(clone) == "one"
    assert up.main(["--back"]) == 1 and text(clone) == "one"
    commit("three")
    assert up.main([]) == 0 and text(clone) == "three"
    # "two" was abandoned, so going back skips it.
    assert up.main(["--back"]) == 0 and text(clone) == "one"


@pytest.mark.parametrize("runs", [
    [], [run(JOB, None)], [run("Python 2.7 on ubuntu-latest", "success")],
    [run(JOB, "success"), run("Lint", "failure")],
])
def test_a_commit_that_did_not_pass_is_refused(deployed, monkeypatch, runs):
    clone, commit = deployed
    commit("two")
    monkeypatch.setattr(up, "check_runs", lambda sha: runs)
    assert up.main([]) == 1 and text(clone) == "one"


def test_a_runner_that_never_came_does_not_block(deployed):
    assert not up.problems([run(JOB, "success"), run("other", "cancelled"),
                            run("later", "skipped"), run("queued", None)], JOB)


def test_an_unsigned_tag_is_refused(deployed):
    clone, commit = deployed
    commit("two")
    subprocess.run(["git", "tag", "v9"], cwd=clone.parent / "src", check=True)
    with pytest.raises(subprocess.CalledProcessError):
        up.main(["--tag", "v9"])
    assert text(clone) == "one"


def test_local_changes_are_not_overwritten(deployed):
    clone, commit = deployed
    commit("two")
    (clone / "f").write_text("mine")
    assert up.main([]) == 1 and text(clone) == "mine"


def test_rewritten_history_is_refused(deployed):
    clone, _ = deployed
    src = clone.parent / "src"
    subprocess.run(["git", "commit", "-q", "--amend", "-m", "rewritten"], cwd=src, check=True)
    with pytest.raises(subprocess.CalledProcessError):
        up.main([])
