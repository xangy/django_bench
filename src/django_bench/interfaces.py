"""Detect when hidden tests depend on names/messages the gold patch invents.

If the gold patch adds a function `foo()` and the tests call `foo()`, a model
that implements the same behaviour under a different name fails. Same for
exact error messages asserted with assertRaisesMessage & co. These are only
flagged (meta.json), not dropped; the decision is made when the problem
statements are written.
"""

from __future__ import annotations

import re

_DEF = re.compile(r"^\+\s*(?:async\s+)?def\s+(\w+)\s*\(")
_CLASS = re.compile(r"^\+\s*class\s+(\w+)\b")
_REMOVED_DEF = re.compile(r"^-\s*(?:async\s+)?(?:def|class)\s+(\w+)\b")
_STRING = re.compile(r"""(?P<q>["'])(?P<s>(?:(?!(?P=q)).){20,}?)(?P=q)""")


def _added_lines(diff: str, py_only: bool = True) -> list[str]:
    lines, current = [], ""
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else ""
            continue
        if line.startswith("+") and (not py_only or current.endswith(".py")):
            lines.append(line)
    return lines


def new_definitions(patch: str) -> list[str]:
    """Functions/classes defined in added lines and not merely moved/renamed in place."""
    added, removed = [], set()
    for line in patch.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        m = _DEF.match(line) or _CLASS.match(line)
        if m and m.group(1) not in added:
            added.append(m.group(1))
        r = _REMOVED_DEF.match(line)
        if r:
            removed.add(r.group(1))
    return [n for n in added if n not in removed and not n.startswith("__")]


def detect(patch: str, test_patch: str) -> dict:
    test_added = "\n".join(_added_lines(test_patch))

    interfaces = [
        name for name in new_definitions(patch)
        if re.search(rf"\b{re.escape(name)}\b", test_added)
    ]

    messages = []
    for line in _added_lines(patch):
        for m in _STRING.finditer(line):
            text = m["s"].strip()
            # Compare on a stable prefix: messages often contain %s / {} placeholders.
            probe = re.split(r"%[sdr(]|\{", text)[0].strip()
            if len(probe) >= 15 and probe in test_added and text not in messages:
                messages.append(text)

    return {"new_interfaces": interfaces, "asserted_messages": messages}
