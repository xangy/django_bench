"""Stage 3: fill `problem_statement` from the Trac ticket of each instance.

problem_statement = "<ticket summary>\\n\\n<ticket description>" (Trac wiki markup
kept as-is). Ticket comments are not included: they often discuss or link the fix.

For instances flagged `interface_dependent` by stage 2 (the tests use names or
check messages that the gold patch introduces), an "Interface requirements"
section is generated from the gold patch and the tests (interfaces.describe)
and appended. It is also saved in meta.json["interface_section"], and
meta.json["problem_statement_check"] records which names / messages the final
problem statement mentions.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import logging
import re
import time
from datetime import UTC, datetime
from pathlib import Path

import httpx

from . import interfaces

log = logging.getLogger(__name__)

TRAC_CSV = "https://code.djangoproject.com/ticket/{}?format=csv"


def fetch_ticket(client: httpx.Client, ticket: int, retries: int = 4) -> dict:
    for attempt in range(1, retries + 1):
        try:
            resp = client.get(TRAC_CSV.format(ticket))
            if resp.status_code < 500 and resp.status_code != 429:
                resp.raise_for_status()
                rows = list(csv.DictReader(io.StringIO(resp.content.decode("utf-8-sig"))))
                if not rows:
                    raise ValueError(f"ticket {ticket}: empty CSV")
                return rows[0]
        except httpx.TransportError as exc:
            log.warning("ticket %d: %s", ticket, exc)
        time.sleep(2**attempt)
    raise RuntimeError(f"ticket {ticket}: failed after {retries} attempts")


NOTE_HEADER = "Interface requirements:"


def build_problem_statement(ticket: dict, interface_section: str = "") -> str:
    summary = ticket["summary"].strip()
    description = ticket["description"].replace("\r\n", "\n").replace("\r", "\n").strip()
    text = f"{summary}\n\n{description}" if description else summary
    if interface_section:
        text += f"\n\n{NOTE_HEADER}\n{interface_section.strip()}"
    return text + "\n"


def interface_names(validation: dict) -> list[str]:
    names = validation.get("new_interfaces", [])
    return names + [n for n in validation.get("before_missing_names", []) if n not in names]


def interface_coverage(problem: str, validation: dict) -> dict:
    def mentioned(text: str) -> bool:
        probe = re.split(r"%[sdr(]|\{", text)[0].strip()
        return bool(probe) and probe in problem

    names = interface_names(validation)
    messages = validation.get("asserted_messages", [])
    return {
        "names_mentioned": [n for n in names if re.search(rf"\b{re.escape(n)}\b", problem)],
        "names_missing": [n for n in names if not re.search(rf"\b{re.escape(n)}\b", problem)],
        "messages_mentioned": [m for m in messages if mentioned(m)],
        "messages_missing": [m for m in messages if not mentioned(m)],
    }


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="django-bench-problems",
        description="Fill problem_statement from the Trac ticket of each instance.",
    )
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--only", type=int, nargs="+", metavar="PR")
    parser.add_argument("--force", action="store_true",
                        help="Overwrite existing problem statements.")
    parser.add_argument("--delay", type=float, default=1.0,
                        help="Seconds between Trac requests (default: 1).")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(message)s",
                        datefmt="%H:%M:%S")

    dirs = sorted(args.dataset.glob("django-PR-*"), key=lambda p: int(p.name.rsplit("-", 1)[1]))
    if args.only:
        wanted = {f"django-PR-{n}" for n in args.only}
        dirs = [d for d in dirs if d.name in wanted]

    rows = []
    with httpx.Client(headers={"User-Agent": "django-bench-collector"}, timeout=30,
                      follow_redirects=True) as client:
        for d in dirs:
            inst_path, meta_path = d / "instance.json", d / "meta.json"
            instance = json.loads(inst_path.read_text())
            meta = json.loads(meta_path.read_text())
            if instance["problem_statement"] and not args.force:
                continue

            ticket = fetch_ticket(client, instance["issue_id"])
            validation = meta.get("validation", {})
            section = ""
            if validation.get("interface_dependent"):
                section = interfaces.describe(instance["patch"], instance["test_patch"],
                                              interface_names(validation))
            instance["problem_statement"] = build_problem_statement(ticket, section)
            meta.pop("interface_note", None)  # hand-written notes are no longer used
            if section:
                meta["interface_section"] = section
            else:
                meta.pop("interface_section", None)
            meta["trac_ticket"] = {
                k: ticket.get(k) for k in
                ("id", "summary", "type", "component", "status", "resolution", "version")
            } | {"fetched_at": datetime.now(UTC).isoformat(timespec="seconds")}

            if validation.get("interface_dependent"):
                meta["problem_statement_check"] = interface_coverage(
                    instance["problem_statement"], validation)
            else:
                meta.pop("problem_statement_check", None)

            inst_path.write_text(json.dumps(instance, indent=2) + "\n", encoding="utf-8")
            meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
            rows.append((d.name, instance["issue_id"], validation.get("status", "-"),
                         ticket["summary"][:70], meta.get("problem_statement_check")))
            log.info("%s <- #%s %s", d.name, instance["issue_id"], ticket["summary"][:70])
            time.sleep(args.delay)

    warnings = 0
    for name, tid, status, summary, check in rows:
        if check and (check["names_missing"] or check["messages_missing"]):
            warnings += 1
            print(f"WARNING {name} (#{tid}, {status}): the problem statement doesn't mention "
                  f"names={check['names_missing']} messages={[m[:60] for m in check['messages_missing']]} "
                  f"that the tests check; see meta.json[\"interface_section\"].")
    with_section = sum(1 for *_, check in rows if check is not None)
    print(f"problem statements: {len(rows)} written, {with_section} with an interface "
          f"section, {warnings} warning(s)")
