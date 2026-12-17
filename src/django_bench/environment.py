"""Test-environment fields of an instance, derived from its base_commit.

    python_version       minimum Python from pyproject.toml `requires-python`
    requirements_cutoff  commit date (UTC) of the last change to
                         tests/requirements/py3.txt at base_commit; the image
                         installs that file with `pip --uploaded-prior-to=<cutoff>`
    base_image           exact Python image the environment is built FROM, e.g.
                         python:3.12.16-slim-trixie (fixes the Python patch release
                         and the Debian release). Chosen when an environment is
                         first built (validate.py) and reused afterwards.

Instances whose base commits share py3.txt, base image and cutoff share one image.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from .gitrepo import GitRepo

REQUIREMENTS_PATH = "tests/requirements/py3.txt"
DEFAULT_PYTHON = "3.12"


def python_version(repo: GitRepo, sha: str) -> str:
    pyproject = repo.show_file(sha, "pyproject.toml")
    m = re.search(r'requires-python\s*=\s*"\s*>=\s*(\d+\.\d+)', pyproject)
    return m.group(1) if m else DEFAULT_PYTHON


def requirements_cutoff(repo: GitRepo, sha: str) -> str:
    stamp = repo.git("log", "-1", "--format=%cI", sha, "--", REQUIREMENTS_PATH).strip()
    if not stamp:
        raise ValueError(f"{REQUIREMENTS_PATH} not found in history of {sha}")
    return datetime.fromisoformat(stamp).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def requirements(repo: GitRepo, sha: str) -> str:
    return repo.show_file(sha, REQUIREMENTS_PATH)


def with_environment_fields(instance: dict, repo: GitRepo) -> dict:
    """Return the instance with python_version / requirements_cutoff placed after `version`
    (base_image, when already recorded, is kept right after them)."""
    sha = instance["base_commit"]
    fields = {"python_version": python_version(repo, sha),
              "requirements_cutoff": requirements_cutoff(repo, sha)}
    if "base_image" in instance:
        fields["base_image"] = instance["base_image"]
    return place_after_version(instance, fields)


def place_after_version(instance: dict, fields: dict) -> dict:
    """Set `fields` on the instance, positioned right after `version`."""
    out: dict = {}
    for key, value in instance.items():
        if key in fields:
            continue
        out[key] = value
        if key == "version":
            out.update(fields)
    if "version" not in instance:
        out.update(fields)
    return out
