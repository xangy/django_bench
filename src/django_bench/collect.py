"""Stage 1: crawl merged PRs and write one benchmark instance directory per PR.

For every merged PR (newest merge first) inside the time window:
  1. Find the commits it landed on `main` and the commit right before them
     (`base_commit`).
  2. Require changes to Django source (django/**/*.py) AND tests (tests/**/*.py).
  3. Split the landed diff into `patch` (source; tests/ and docs/ excluded)
     and `test_patch` (tests/ only).
  4. Write django-PR-{number}/instance.json, tests.patch and meta.json.

`problem_statement` stays empty (filled later from Trac) and FAIL_TO_PASS /
PASS_TO_PASS stay empty (filled by stage 2, which runs the tests).
"""

from __future__ import annotations

import json
import logging
import re
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from .environment import with_environment_fields
from .github import GitHub
from .gitrepo import GitError, GitRepo

log = logging.getLogger(__name__)

REPO = "django/django"
REPO_URL = f"https://github.com/{REPO}.git"
BRANCH = "main"
TRAC_TICKET_URL = "https://code.djangoproject.com/ticket/{}"

TICKET_CLAUSE = re.compile(r"\b(Fixed|Refs)\s+((?:#\d+(?:\s*,\s*|\s+and\s+)?)+)", re.I)
# Matches both `VERSION = (6, 1, ...)` and `VERSION = VersionTuple(6, 2, ...)`.
VERSION_RE = re.compile(r"^VERSION\s*=\s*\w*\(\s*(\d+)\s*,\s*(\d+)", re.M)


# --- small helpers ------------------------------------------------------------


def parse_ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def subject(message: str) -> str:
    return message.strip().splitlines()[0].strip() if message.strip() else ""


def ticket_refs(texts: list[str]) -> dict[str, list[int]]:
    """Collect Trac ticket numbers from 'Fixed #1, Refs #2 -- ...' style text."""
    refs: dict[str, list[int]] = {"fixed": [], "refs": []}
    for text in texts:
        for line in text.splitlines():
            head = line.split(" -- ", 1)[0]
            for kind, numbers in TICKET_CLAUSE.findall(head):
                bucket = refs[kind.lower()]
                for num in re.findall(r"#(\d+)", numbers):
                    if int(num) not in bucket:
                        bucket.append(int(num))
    return refs


def classify(path: str) -> str:
    if path.startswith("tests/"):
        return "test"
    if path.startswith("docs/"):
        return "doc"
    return "code"


def django_version(repo: GitRepo, sha: str) -> str:
    match = VERSION_RE.search(repo.show_file(sha, "django/__init__.py"))
    if not match:
        raise ValueError(f"VERSION not found in django/__init__.py at {sha}")
    return f"{match.group(1)}.{match.group(2)}"


# --- landing resolution ---------------------------------------------------------


@dataclass
class Landing:
    base_commit: str
    landed_commits: list[str]  # oldest first
    messages: list[str]
    method: str  # "rebase" | "squash" | "merge_commit"


class Skip(Exception):
    """Raised to skip a PR with a machine-readable reason."""

    def __init__(self, reason: str, detail: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.detail = detail


def resolve_landing(gh: GitHub, repo: GitRepo, pr: dict) -> Landing:
    merge = pr.get("merge_commit_sha")
    if not merge or not repo.has_commit(merge) or not repo.is_ancestor(merge, BRANCH):
        raise Skip("merge_commit_not_on_main", str(merge))

    parents = repo.parents(merge)
    if len(parents) == 2:  # true merge commit ("Create a merge commit" button)
        msg = repo.first_parent_chain(merge, 1)[0][1]
        return Landing(parents[0], [merge], [msg], "merge_commit")

    pr_commits = gh.pull_commits(REPO, pr["number"])
    n = len(pr_commits)
    chain = list(reversed(repo.first_parent_chain(merge, max(n, 1))))  # oldest first

    if n <= 1:
        sha, msg = chain[-1]
        return Landing(repo.rev_parse(f"{merge}~1"), [sha], [msg], "rebase")

    landed_subjects = [subject(m) for _, m in chain]
    pr_subjects = [subject(c["commit"]["message"]) for c in pr_commits]
    if landed_subjects == pr_subjects:
        return Landing(
            repo.rev_parse(f"{merge}~{n}"),
            [sha for sha, _ in chain],
            [m for _, m in chain],
            "rebase",
        )

    # Squash merge: one landed commit whose subject is the PR title (+ " (#N)").
    merge_msg = chain[-1][1]
    if subject(merge_msg).removesuffix(f" (#{pr['number']})") == pr["title"].strip():
        return Landing(repo.rev_parse(f"{merge}~1"), [merge], [merge_msg], "squash")

    raise Skip(
        "landing_unclear",
        f"PR has {n} commits but they do not match the commits on {BRANCH}",
    )


# --- per-PR processing ------------------------------------------------------------


def build_instance(gh: GitHub, repo: GitRepo, pr: dict) -> tuple[dict, dict]:
    number = pr["number"]
    landing = resolve_landing(gh, repo, pr)
    head = landing.landed_commits[-1]

    files = repo.changed_files(landing.base_commit, head)
    groups: dict[str, list[str]] = {"code": [], "test": [], "doc": []}
    for f in files:
        groups[classify(f)].append(f)

    source_py = [f for f in groups["code"] if f.startswith("django/") and f.endswith(".py")]
    test_py = [f for f in groups["test"] if f.endswith(".py")]
    if not source_py and not test_py:
        raise Skip("no_code_no_tests")
    if not source_py:
        raise Skip("no_source_changes")
    if not test_py:
        raise Skip("no_test_changes")

    refs = ticket_refs([pr["title"], *landing.messages])
    ticket = (refs["fixed"] or refs["refs"] or [None])[0]
    if ticket is None:
        raise Skip("no_trac_ticket")

    patch = repo.diff(landing.base_commit, head, [".", ":(exclude)tests", ":(exclude)docs"])
    test_patch = repo.diff(landing.base_commit, head, ["tests"])

    instance = {
        "instance_id": f"django__django-{number}",
        "repo": REPO,
        "issue_id": ticket,
        "base_commit": landing.base_commit,
        "problem_statement": "",
        "version": django_version(repo, landing.base_commit),
        "issue_url": TRAC_TICKET_URL.format(ticket),
        "pr_url": pr["html_url"],
        "patch": patch,
        "test_patch": test_patch,
        "created_at": pr["created_at"],
        "FAIL_TO_PASS": [],
        "PASS_TO_PASS": [],
    }
    instance = with_environment_fields(instance, repo)
    meta = {
        "pr_number": number,
        "pr_title": pr["title"],
        "merged_at": pr["merged_at"],
        "merge_commit_sha": pr["merge_commit_sha"],
        "landing_method": landing.method,
        "landed_commits": landing.landed_commits,
        "ticket_refs": refs,
        "ticket_ref_type": "fixed" if refs["fixed"] else "refs",
        "files": {
            "code": groups["code"],
            "tests": groups["test"],
            "docs_excluded_from_patch": groups["doc"],
        },
        "collected_at": datetime.now(UTC).isoformat(timespec="seconds"),
    }
    return instance, meta


def write_instance(out_dir: Path, instance: dict, meta: dict) -> Path:
    number = meta["pr_number"]
    final = out_dir / f"django-PR-{number}"
    tmp = out_dir / f".tmp-django-PR-{number}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    (tmp / "instance.json").write_text(json.dumps(instance, indent=2) + "\n", encoding="utf-8")
    (tmp / "tests.patch").write_text(instance["test_patch"], encoding="utf-8")
    (tmp / "meta.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    shutil.rmtree(final, ignore_errors=True)
    tmp.rename(final)
    return final


# --- crawl ------------------------------------------------------------------------


@dataclass
class Report:
    since: str
    until: str | None = None
    limit: int | None = None
    accepted: list[int] = field(default_factory=list)
    already_present: list[int] = field(default_factory=list)
    skipped: list[dict] = field(default_factory=list)
    errors: list[dict] = field(default_factory=list)

    def summary(self) -> dict:
        reasons: dict[str, int] = {}
        for s in self.skipped:
            reasons[s["reason"]] = reasons.get(s["reason"], 0) + 1
        return {
            "since": self.since,
            "until": self.until,
            "limit": self.limit,
            "accepted": len(self.accepted),
            "already_present": len(self.already_present),
            "skipped": len(self.skipped),
            "errors": len(self.errors),
            "skip_reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])),
        }


def collect_merged_prs(gh: GitHub, since: datetime, until: datetime | None = None) -> list[dict]:
    """Merged PRs into main with since <= merged_at < until, newest merge first.

    The list endpoint is sorted by `updated_at` desc. Since a PR's updated_at
    is never earlier than its merged_at, crawling can stop at the first PR
    whose updated_at is older than the cutoff.
    """
    merged = []
    for pr in gh.iter_closed_pulls(REPO):
        if parse_ts(pr["updated_at"]) < since:
            break
        if (
            pr.get("merged_at")
            and parse_ts(pr["merged_at"]) >= since
            and (until is None or parse_ts(pr["merged_at"]) < until)
            and pr["base"]["ref"] == BRANCH
        ):
            merged.append(pr)
    merged.sort(key=lambda p: p["merged_at"], reverse=True)
    return merged


def run(
    gh: GitHub,
    repo_path: Path,
    out_dir: Path,
    since: datetime,
    limit: int | None = None,
    force: bool = False,
    until: datetime | None = None,
) -> Report:
    out_dir.mkdir(parents=True, exist_ok=True)
    repo = GitRepo.ensure(repo_path, REPO_URL, BRANCH)
    report = Report(since=since.isoformat(), until=until.isoformat() if until else None,
                    limit=limit)

    prs = collect_merged_prs(gh, since, until)
    log.info("Found %d merged PRs since %s%s", len(prs), since.date(),
             f" until {until.date()}" if until else "")

    for pr in prs:
        if limit is not None and len(report.accepted) + len(report.already_present) >= limit:
            break
        number = pr["number"]
        if not force and (out_dir / f"django-PR-{number}" / "instance.json").exists():
            report.already_present.append(number)
            continue
        try:
            instance, meta = build_instance(gh, repo, pr)
        except Skip as skip:
            log.info("PR #%d skipped: %s %s", number, skip.reason, skip.detail)
            report.skipped.append(
                {"pr": number, "reason": skip.reason, "detail": skip.detail, "title": pr["title"]}
            )
            continue
        except (GitError, ValueError) as exc:
            log.error("PR #%d failed: %s", number, exc)
            report.errors.append({"pr": number, "error": str(exc), "title": pr["title"]})
            continue
        path = write_instance(out_dir, instance, meta)
        report.accepted.append(number)
        log.info("PR #%d accepted -> %s", number, path.name)

    report_path = out_dir / "_collect_report.json"
    report_path.write_text(
        json.dumps({"summary": report.summary(), **report.__dict__}, indent=2) + "\n",
        encoding="utf-8",
    )
    return report
