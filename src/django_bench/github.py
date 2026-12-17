"""Minimal GitHub REST client with pagination and rate-limit handling."""

from __future__ import annotations

import logging
import time
from collections.abc import Iterator
from typing import Any

import httpx

log = logging.getLogger(__name__)

API = "https://api.github.com"


class GitHub:
    def __init__(self, token: str | None, max_retries: int = 5) -> None:
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "django-bench-collector",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        else:
            log.warning(
                "GITHUB_TOKEN not set: unauthenticated requests are limited to 60/hour."
            )
        self.client = httpx.Client(base_url=API, headers=headers, timeout=30.0)
        self.max_retries = max_retries

    def close(self) -> None:
        self.client.close()

    def _request(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self.client.get(url, params=params)
            except httpx.TransportError as exc:
                wait = 2**attempt
                log.warning("Network error %s; retrying in %ss", exc, wait)
                time.sleep(wait)
                continue

            if resp.status_code in (403, 429) and self._is_rate_limited(resp):
                wait = self._rate_limit_wait(resp)
                log.warning("Rate limited; sleeping %ss until reset", wait)
                time.sleep(wait)
                continue
            if resp.status_code >= 500:
                wait = 2**attempt
                log.warning("GitHub %s on %s; retrying in %ss", resp.status_code, url, wait)
                time.sleep(wait)
                continue
            if resp.status_code == 401:
                raise RuntimeError(
                    "GitHub rejected GITHUB_TOKEN (401 Bad credentials). Check the "
                    "token in .env or any GITHUB_TOKEN exported in your shell."
                )
            resp.raise_for_status()
            return resp
        raise RuntimeError(f"GitHub request failed after {self.max_retries} attempts: {url}")

    @staticmethod
    def _is_rate_limited(resp: httpx.Response) -> bool:
        return (
            resp.headers.get("X-RateLimit-Remaining") == "0"
            or "retry-after" in resp.headers
            or "rate limit" in resp.text.lower()
        )

    @staticmethod
    def _rate_limit_wait(resp: httpx.Response) -> int:
        if "retry-after" in resp.headers:
            return int(resp.headers["retry-after"]) + 1
        reset = resp.headers.get("X-RateLimit-Reset")
        if reset:
            return max(int(reset) - int(time.time()), 0) + 2
        return 60

    def paginate(self, path: str, params: dict[str, Any] | None = None) -> Iterator[dict]:
        """Yield items page by page, following the Link: rel="next" header."""
        url: str | None = path
        page_params = {"per_page": 100, **(params or {})}
        page = 1
        while url:
            log.info("Fetching %s (page %d)", path, page)
            resp = self._request(url, params=page_params)
            yield from resp.json()
            url = resp.links.get("next", {}).get("url")
            page_params = None  # the "next" URL already carries the query string
            page += 1

    def iter_closed_pulls(self, repo: str) -> Iterator[dict]:
        """Closed PRs, most recently updated first."""
        return self.paginate(
            f"/repos/{repo}/pulls",
            {"state": "closed", "sort": "updated", "direction": "desc"},
        )

    def pull_commits(self, repo: str, number: int) -> list[dict]:
        return list(self.paginate(f"/repos/{repo}/pulls/{number}/commits"))
