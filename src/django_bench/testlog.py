"""Parse Django `runtests.py -v 2` output into per-test statuses.

Progress lines look like (Python >= 3.12, test id includes the method name):

    test_foo (app.tests.FooTests.test_foo) ... ok
    test_bar (app.tests.FooTests.test_bar)
    Docstring first line ... FAIL

and the summary at the end repeats failures, including subTest failures that
the progress line may not show:

    FAIL: test_bar (app.tests.FooTests.test_bar) (value=1)
    ERROR: app.test_mod (unittest.loader._FailedTest.app.test_mod)
"""

from __future__ import annotations

import re

PASSED = "PASSED"
FAILED = "FAILED"
SKIPPED = "SKIPPED"
XFAIL = "XFAIL"
XPASS = "XPASS"

_TEST_START = re.compile(r"^(?P<name>\w+) \((?P<id>[\w.]+)\)(?P<rest>.*)$")
_STATUS_INLINE = re.compile(
    r" \.\.\. (?P<status>ok|FAIL|ERROR|skipped|expected failure|unexpected success)\b"
)
_STATUS_ALONE = re.compile(
    r"^(?P<status>ok|FAIL|ERROR|skipped|expected failure|unexpected success)\b"
)
_SUMMARY = re.compile(r"^(?P<kind>FAIL|ERROR): (?P<name>\w+) \((?P<id>[\w.]+)\)")

_STATUS_MAP = {
    "ok": PASSED,
    "FAIL": FAILED,
    "ERROR": FAILED,
    "skipped": SKIPPED,
    "expected failure": XFAIL,
    "unexpected success": XPASS,
}

# Errors that indicate the tests reference names that don't exist yet.
_MISSING_NAME_PATTERNS = [
    re.compile(r"ImportError: cannot import name '(?P<name>\w+)'"),
    re.compile(r"AttributeError: .*has no attribute '(?P<name>\w+)'"),
    re.compile(r"TypeError: .*unexpected keyword argument '(?P<name>\w+)'"),
    re.compile(r"ModuleNotFoundError: No module named '(?P<name>[\w.]+)'"),
]


def _test_id(name: str, ident: str) -> str:
    """Normalize to a runner label: app.module.Class.test_method."""
    return ident if ident.endswith("." + name) else f"{ident}.{name}"


def parse(output: str) -> dict[str, str]:
    results: dict[str, str] = {}
    pending: str | None = None
    for line in output.splitlines():
        start = _TEST_START.match(line)
        if start:
            pending = _test_id(start["name"], start["id"])
            status = _STATUS_INLINE.search(start["rest"])
            if status:
                results[pending] = _STATUS_MAP[status["status"]]
                pending = None
            continue
        if pending:
            status = _STATUS_INLINE.search(line) or _STATUS_ALONE.match(line)
            if status:
                results[pending] = _STATUS_MAP[status["status"]]
                pending = None

    # Summary blocks are authoritative for failures (covers subTest failures).
    for line in output.splitlines():
        summary = _SUMMARY.match(line)
        if summary and not summary["id"].startswith("unittest."):
            results[_test_id(summary["name"], summary["id"])] = FAILED
    return results


def load_errors(output: str) -> list[str]:
    """Modules/classes that failed before any test in them could run."""
    errors = []
    for line in output.splitlines():
        m = re.match(r"^ERROR: (\S+) \((unittest\.loader\._FailedTest[\w.]*)\)", line)
        if m:
            errors.append(m.group(1))
        m = re.match(r"^ERROR: (setUpClass|setUpModule|tearDownClass) \(([\w.]+)\)", line)
        if m:
            errors.append(f"{m.group(2)} ({m.group(1)})")
    return errors


def missing_names(output: str) -> list[str]:
    names: list[str] = []
    for line in output.splitlines():
        for pattern in _MISSING_NAME_PATTERNS:
            m = pattern.search(line)
            if m and m["name"] not in names:
                names.append(m["name"])
    return names
