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

    messages = asserted_templates(patch, test_patch)

    return {"new_interfaces": interfaces, "asserted_messages": messages}


# --- problem-statement section ---------------------------------------------------
#
# describe() turns the detected names/messages into text for the problem statement:
# where each new name is defined, and each asserted message as its template from
# the gold patch plus concrete examples from the tests.

_LITERAL = re.compile(r"""(?<![\w])(?:[rRbBfFuU]{1,2})?(?P<q>["'])(?P<s>(?:\\.|(?!(?P=q)).)*)(?P=q)""")
_HUNK = re.compile(r"^@@ [^@]* @@ ?(?P<ctx>.*)$")
_CODE_DEF = re.compile(r"^(?P<indent>\s*)(?:async\s+)?(?P<kind>def|class)\s+(?P<name>\w+)\b")
_PLACEHOLDER = re.compile(r"%[sdr(]|\{")


def _probe(text: str) -> str:
    return _PLACEHOLDER.split(text)[0].strip()


def _unescape(s: str) -> str:
    return s.replace("\\'", "'").replace('\\"', '"').replace("\\\\", "\\")


def _added_blocks(diff: str) -> list[list[str]]:
    """Runs of consecutive added lines in .py files, without the leading '+'."""
    blocks: list[list[str]] = []
    current_file, block = "", []
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current_file = line[6:] if line.startswith("+++ b/") else ""
        if line.startswith("+") and not line.startswith("+++") and current_file.endswith(".py"):
            block.append(line[1:])
            continue
        if block:
            blocks.append(block)
            block = []
    if block:
        blocks.append(block)
    return blocks


def string_literals(diff: str) -> list[str]:
    """String literals in added lines, with implicit concatenation across lines joined
    ("Bad argument ... was already" / "registered via extra()." -> one string)."""
    out: list[str] = []
    for block in _added_blocks(diff):
        pending: str | None = None
        for code in block:
            text = code.strip()
            lits = list(_LITERAL.finditer(text))
            if pending is not None:
                if lits and lits[0].start() == 0:
                    pending += _unescape(lits[0]["s"])
                    lits = lits[1:]
                    if not lits and not text[_LITERAL.match(text).end():].strip():
                        continue  # the concatenation may go on
                out.append(pending)
                pending = None
            for i, m in enumerate(lits):
                value = _unescape(m["s"])
                ends_line = i == len(lits) - 1 and not text[m.end():].strip()
                if ends_line:
                    pending = value
                else:
                    out.append(value)
        if pending is not None:
            out.append(pending)
    return out


def _definitions(patch: str) -> dict[str, str]:
    """name -> 'Class.name (path)' or 'name (path)' for definitions on added lines."""
    found: dict[str, str] = {}
    path, stack = "", []  # stack of (indent, class name)
    for line in patch.splitlines():
        if line.startswith("+++ "):
            path, stack = (line[6:] if line.startswith("+++ b/") else ""), []
            continue
        if line.startswith("--- ") or line.startswith("diff "):
            continue
        hunk = _HUNK.match(line)
        if hunk:
            ctx = _CODE_DEF.match(hunk["ctx"])
            stack = [(len(ctx["indent"]), ctx["name"])] if ctx and ctx["kind"] == "class" else []
            continue
        if not line or line[0] not in " +" or not path.endswith(".py"):
            continue
        code = line[1:]
        if not code.strip():
            continue
        indent = len(code) - len(code.lstrip())
        while stack and indent <= stack[-1][0]:
            stack.pop()
        m = _CODE_DEF.match(code)
        if not m:
            continue
        if line[0] == "+" and m["name"] not in found:
            owner = f"{stack[-1][1]}." if stack else ""
            found[m["name"]] = f"`{owner}{m['name']}` ({path})"
        if m["kind"] == "class":
            stack.append((indent, m["name"]))
    return found


def asserted_templates(patch: str, test_patch: str) -> list[str]:
    """Strings added by the gold patch whose fixed prefix (up to the first
    placeholder) appears in a string added by the tests. Both sides have implicit
    concatenation joined, so messages split over several lines still match."""
    test_strings = string_literals(test_patch)
    templates: list[str] = []
    for text in string_literals(patch):
        text = text.strip()
        probe = _probe(text)
        if (len(text) >= 20 and len(probe) >= 15 and text not in templates
                and any(probe in t for t in test_strings)):
            templates.append(text)
    return templates


def describe(patch: str, test_patch: str, names: list[str]) -> str:
    """Interface section for the problem statement ('' if nothing to state)."""
    lines: list[str] = []

    if names:
        where = _definitions(patch)
        lines.append("The tests use these new names:")
        lines += [f"- {where.get(n, f'`{n}`')}" for n in names]

    test_strings = string_literals(test_patch)
    templates = asserted_templates(patch, test_patch)
    if templates:
        if lines:
            lines.append("")
        lines.append("The tests check these messages exactly ({...} and %-style "
                     "placeholders are filled in at runtime):")
        for template in templates:
            lines.append(f'- "{template}"')
            probe = _probe(template)
            examples = [s for s in dict.fromkeys(test_strings)
                        if probe in s and s.strip() != template][:2]
            lines += [f'  e.g. "{e}"' for e in examples]
    return "\n".join(lines)
