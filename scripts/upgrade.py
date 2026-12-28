#!/usr/bin/env python3
"""Upgrade a deployed checkout, or go back to the version before.

    python scripts/upgrade.py            move to the newest commit on main
    python scripts/upgrade.py --tag v6   move to a signed release tag
    python scripts/upgrade.py --back     return to the version run before this one

Run it with the Python that runs the bot, then restart the bot.

It refuses a commit whose tests failed on GitHub, or whose tests for this
Python version have not passed yet.  It installs only the packages pinned by
hash in requirements.lock.  Each version it installs gets a local
``deployed/<time>`` tag, which is what ``--back`` uses.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess  # nosec B404
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_OS = {"darwin": "macos-latest", "win32": "windows-latest"}


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, text=True,  # nosec B603 B607
                          stdout=subprocess.PIPE).stdout.strip()


def own_job() -> str:
    """Name of the test job that matches this machine."""
    return (f"Python {sys.version_info[0]}.{sys.version_info[1]} on "
            f"{_OS.get(sys.platform, 'ubuntu-latest')}")


def problems(runs: list[dict], job: str) -> list[str]:
    """Why a commit with these GitHub check runs should not be deployed."""
    bad = [f"{r['name']}: {r['conclusion']}" for r in runs
           if r.get("conclusion") in ("failure", "timed_out", "action_required")]
    if not any(r["name"] == job and r.get("conclusion") == "success" for r in runs):
        bad.append(f"{job}: not passed yet")
    return bad


def check_runs(sha: str) -> list[dict]:
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", git("remote", "get-url", "origin"))
    if not m:
        raise SystemExit("origin is not on GitHub, so its test results cannot be read")
    url = f"https://api.github.com/repos/{m[1]}/commits/{sha}/check-runs?per_page=100"
    with urllib.request.urlopen(url, timeout=20) as r:  # nosec B310 - https literal
        return json.load(r)["check_runs"]


def mark() -> None:
    """Tag the current commit as deployed, once."""
    if not git("tag", "--points-at", "HEAD", "--list", "deployed/*"):
        now = time.time()
        git("tag", "--no-sign", time.strftime("deployed/%Y%m%dT%H%M%S", time.gmtime(now))
            + f".{int(now % 1 * 1e6):06d}")


def previous() -> str | None:
    """The newest deployed tag before the current commit's own."""
    head = git("rev-parse", "HEAD")
    older = None
    for tag in sorted(git("tag", "--list", "deployed/*").split()):
        if git("rev-parse", f"{tag}^{{commit}}") == head:
            return older
        older = tag
    return older


def install() -> None:
    subprocess.run([sys.executable, "-m", "pip", "install", "--quiet",  # nosec B603
                    "--require-hashes", "-r", str(ROOT / "requirements.lock")], check=True)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--tag", help="a signed release tag instead of the newest main")
    ap.add_argument("--back", action="store_true", help="return to the version before")
    ap.add_argument("--skip-checks", action="store_true",
                    help="do not ask GitHub whether the tests passed")
    a = ap.parse_args(argv)
    if git("status", "--porcelain", "--untracked-files=no"):
        print("Tracked files were changed here. Commit or undo that first:\n"
              + git("status", "--short", "--untracked-files=no"))
        return 1
    mark()
    if a.back:
        tag = previous()
        if tag is None:
            print("No earlier deployed version is recorded.")
            return 1
        left = git("tag", "--points-at", "HEAD", "--list", "deployed/*").split()
        git("checkout", "--quiet", "--detach", tag)
        git("tag", "-d", *left)   # so a later --back does not return to it
    else:
        git("fetch", "--quiet", "--tags", "origin", "main")
        if a.tag:
            git("verify-tag", a.tag)   # fails unless signed by a key you trust
        sha = git("rev-parse", f"{a.tag}^{{commit}}" if a.tag else "origin/main")
        bad = [] if a.skip_checks else problems(check_runs(sha), own_job())
        if bad:
            print(f"Not upgrading to {sha[:7]}:\n  " + "\n  ".join(bad))
            return 1
        if a.tag:
            git("checkout", "--quiet", "--detach", sha)
        else:
            git("checkout", "--quiet", "main")
            git("merge", "--quiet", "--ff-only", sha)
    install()
    mark()
    print(f"Now at {git('log', '-1', '--format=%h %s')}\nRestart the bot to use it.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except subprocess.CalledProcessError as e:
        raise SystemExit(f"stopped: {' '.join(map(str, e.cmd[:4]))} failed") from None
