"""Build SWE-bench style benchmark instances from merged django/django PRs."""

from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path

from dotenv import load_dotenv


def months_ago(now: datetime, months: int) -> datetime:
    year, month = divmod(now.month - 1 - months, 12)
    year += now.year
    month += 1
    # Clamp the day, e.g. May 31 - 3 months -> Feb 28/29.
    for day in range(now.day, 0, -1):
        try:
            return now.replace(year=year, month=month, day=day)
        except ValueError:
            continue
    raise AssertionError("unreachable")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="django-bench",
        description="Stage 1: collect merged django/django PRs with code + tests "
        "into django-PR-{number}/ benchmark directories.",
    )
    parser.add_argument("--months", type=int, default=3,
                        help="Only PRs merged within the last N months (default: 3).")
    parser.add_argument("--since", type=str,
                        help="Explicit cutoff date YYYY-MM-DD (overrides --months).")
    parser.add_argument("--until", type=str,
                        help="Only PRs merged before this time (exclusive), as YYYY-MM-DD or "
                        "an ISO timestamp such as 2026-12-17T09:14:33Z (UTC if no zone). "
                        "Default: no upper bound. Use it to re-create an earlier crawl.")
    parser.add_argument("--limit", type=int,
                        help="Stop after this many instances exist in the output dir.")
    parser.add_argument("--out", type=Path, default=Path("dataset"),
                        help="Output directory (default: ./dataset).")
    parser.add_argument("--repo-cache", type=Path, default=Path(".cache/django.git"),
                        help="Local bare clone of django/django (created if missing).")
    parser.add_argument("--force", action="store_true",
                        help="Rebuild instances that already exist.")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(message)s",
        datefmt="%H:%M:%S",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)

    # .env wins over the shell so a stale exported GITHUB_TOKEN can't shadow it.
    load_dotenv(override=True)
    now = datetime.now(UTC)
    if args.since:
        since = datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=UTC)
    else:
        since = months_ago(now, args.months).replace(hour=0, minute=0, second=0, microsecond=0)
    until = None
    if args.until:
        until = datetime.fromisoformat(args.until.replace("Z", "+00:00"))
        until = until if until.tzinfo else until.replace(tzinfo=UTC)

    from .collect import run
    from .github import GitHub

    gh = GitHub(os.environ.get("GITHUB_TOKEN") or None)
    try:
        report = run(gh, args.repo_cache, args.out, since, limit=args.limit, force=args.force,
                     until=until)
    finally:
        gh.close()
    print(json.dumps(report.summary(), indent=2))
