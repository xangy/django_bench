"""Export the dataset for use in other projects.

    <out>/
    ├── dataset.jsonl   one instance per line (instance.json records)
    ├── Dockerfile      test environment; build args come from each record
    └── README.md       how to build the environment and run/score the tests

Only instances with validation status "valid" are exported unless
--include-dropped is given. The validation-only harness (entrypoint.sh,
run_tests.sh) is not exported: how code and patches reach the container is up
to the evaluator.
"""

from __future__ import annotations

import argparse
import json
import shutil
from pathlib import Path

from .validate import DOCKERFILE

PACKAGE_DIR = Path(__file__).parent
REQUIRED_FIELDS = ("python_version", "requirements_cutoff", "base_image")


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="django-bench-export",
        description="Write dataset.jsonl, the environment Dockerfile and a README.",
    )
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--out", type=Path, default=Path("dist/django-bench"))
    parser.add_argument("--include-dropped", action="store_true",
                        help="Also export instances that failed validation.")
    args = parser.parse_args()

    instances, skipped = [], []
    for d in sorted(args.dataset.glob("django-PR-*"), key=lambda p: int(p.name.rsplit("-", 1)[1])):
        instance = json.loads((d / "instance.json").read_text())
        validation = json.loads((d / "meta.json").read_text()).get("validation", {})
        if validation.get("status") != "valid" and not args.include_dropped:
            skipped.append(f"{d.name} ({validation.get('status', 'unvalidated')}: {validation.get('reason', '')})")
            continue
        missing = [f for f in REQUIRED_FIELDS if f not in instance]
        if missing:
            raise SystemExit(f"{d.name} lacks {missing}; run django-bench-validate first")
        instances.append(instance)

    out: Path = args.out
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    with (out / "dataset.jsonl").open("w", encoding="utf-8") as f:
        for instance in instances:
            f.write(json.dumps(instance, ensure_ascii=False) + "\n")
    shutil.copy2(DOCKERFILE, out / "Dockerfile")
    shutil.copy2(PACKAGE_DIR / "harness" / "BUNDLE_README.md", out / "README.md")

    envs = sorted({(i["base_image"], i["requirements_cutoff"]) for i in instances})
    print(f"Exported {len(instances)} instances ({len(envs)} environment(s)) to {out}")
    for base_image, cutoff in envs:
        print(f"  {base_image}, requirements cutoff {cutoff}")
    if skipped:
        print(f"Skipped {len(skipped)}: " + ", ".join(skipped))
