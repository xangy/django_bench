"""Thin wrapper around a local bare clone of the target repository.

A bare clone is used because it keeps its config at <repo>/config instead of
<repo>/.git/config, and `--template=` skips copying hook samples. It is a full
clone (~300 MB for Django): a blobless clone fetches files one at a time on
checkout, which is far too slow for stage 2.
"""

from __future__ import annotations

import logging
import subprocess
from pathlib import Path

log = logging.getLogger(__name__)


class GitError(RuntimeError):
    pass


class GitRepo:
    def __init__(self, path: Path) -> None:
        self.path = path

    def git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(
            ["git", "--git-dir", str(self.path), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="surrogateescape",
        )
        if check and proc.returncode != 0:
            raise GitError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout

    @classmethod
    def ensure(cls, path: Path, url: str, branch: str = "main") -> GitRepo:
        if not path.exists():
            log.info("Cloning %s into %s (bare)", url, path)
            path.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                ["git", "clone", "--quiet", "--bare", "--template=", url, str(path)],
                check=True,
            )
        repo = cls(path)
        log.info("Updating %s from origin", branch)
        repo.git("fetch", "--quiet", "origin", f"+refs/heads/{branch}:refs/heads/{branch}")
        return repo

    # --- queries -----------------------------------------------------------

    def _succeeds(self, *args: str) -> bool:
        return (
            subprocess.run(
                ["git", "--git-dir", str(self.path), *args], capture_output=True
            ).returncode
            == 0
        )

    def is_ancestor(self, commit: str, of: str) -> bool:
        return self._succeeds("merge-base", "--is-ancestor", commit, of)

    def has_commit(self, sha: str) -> bool:
        return self._succeeds("cat-file", "-e", f"{sha}^{{commit}}")

    def rev_parse(self, rev: str) -> str:
        return self.git("rev-parse", "--verify", f"{rev}^{{commit}}").strip()

    def parents(self, sha: str) -> list[str]:
        return self.git("rev-list", "--parents", "-n", "1", sha).split()[1:]

    def first_parent_chain(self, sha: str, n: int) -> list[tuple[str, str]]:
        """(sha, full message) for `sha` and its n-1 first-parent ancestors, newest first."""
        out = self.git("log", "--first-parent", f"-{n}", "--format=%H%x00%B%x1e", sha)
        commits = []
        for record in out.split("\x1e"):
            record = record.strip("\n")
            if record:
                h, msg = record.split("\x00", 1)
                commits.append((h, msg.strip()))
        return commits

    def changed_files(self, base: str, head: str) -> list[str]:
        out = self.git("diff", "--name-only", "--no-renames", base, head)
        return [line for line in out.splitlines() if line]

    def diff(self, base: str, head: str, pathspecs: list[str]) -> str:
        return self.git("diff", "--binary", "--no-renames", base, head, "--", *pathspecs)

    def show_file(self, sha: str, path: str) -> str:
        return self.git("show", f"{sha}:{path}")
