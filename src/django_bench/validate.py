"""Stage 2: run each instance's tests in Podman and fill FAIL_TO_PASS / PASS_TO_PASS.

Per instance, three container runs on SQLite:

    before  = base_commit + test_patch
    after   = base_commit + test_patch + patch
    after2  = same as `after`, to detect flaky tests

Classification:
    FAIL_TO_PASS: failed/errored/missing in `before`, passed in `after`
    PASS_TO_PASS: passed in both
    dropped:      patch doesn't apply, empty FAIL_TO_PASS, any pass->fail,
                  or `after` and `after2` disagree (flaky)

Nothing from the host is mounted into containers: the source tree (git archive
of base_commit) and the patches are streamed on stdin as concatenated tar
archives, and containers run with --network=none.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import logging
import os
import re
import subprocess
import tarfile
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from . import environment, interfaces, testlog
from .collect import BRANCH, REPO_URL
from .gitrepo import GitRepo

log = logging.getLogger(__name__)

ENV_IMAGE_REPO = "localhost/django-bench-env"   # built from the exported Dockerfile
IMAGE_REPO = "localhost/django-bench"           # env image + this project's harness layer

# Exported environment definition (see environment.py for its build args).
DOCKERFILE = Path(__file__).parent / "harness" / "Dockerfile"
# Validation-only layer on top of the environment image:
#   Containerfile   FROM ${BASE_IMAGE}; adds the two scripts below
#   entrypoint.sh   unpacks the stdin tar stream, drops to the `bench` user
#   run_tests.sh    applies the patches and runs runtests.py on $LABELS
HARNESS_DIR = Path(__file__).parent / "harness" / "django"
HARNESS_FILES = ("Containerfile", "entrypoint.sh", "run_tests.sh")


# --- podman -----------------------------------------------------------------------


def podman_cmd() -> list[str]:
    # With CONTAINER_HOST set, talk to the Podman API socket directly (no SSH).
    return ["podman", "--remote"] if os.environ.get("CONTAINER_HOST") else ["podman"]


def podman(*args: str, check: bool = True, **kw) -> subprocess.CompletedProcess:
    proc = subprocess.run([*podman_cmd(), *args], capture_output=True, **kw)
    if check and proc.returncode != 0:
        err = proc.stderr.decode(errors="replace") if isinstance(proc.stderr, bytes) else proc.stderr
        raise RuntimeError(f"podman {' '.join(args[:3])} failed: {err.strip()[-2000:]}")
    return proc


_build_lock = threading.Lock()


@dataclass
class ImageSpec:
    env_tag: str          # environment image (exported Dockerfile)
    tag: str              # environment + harness layer (what validation runs)
    base_image: str
    cutoff: str
    requirements: str


def image_spec(repo: GitRepo, instance: dict) -> ImageSpec:
    """Environment identity = base image + requirements cutoff + py3.txt + Dockerfile."""
    base_image, cutoff = instance["base_image"], instance["requirements_cutoff"]
    requirements = environment.requirements(repo, instance["base_commit"])
    env_digest = hashlib.sha256()
    for part in (DOCKERFILE.read_bytes(), base_image.encode(), cutoff.encode(), requirements.encode()):
        env_digest.update(part)
    env_name = f"{base_image.split(':', 1)[1]}-{cutoff[:10]}-{env_digest.hexdigest()[:10]}"
    harness_digest = hashlib.sha256()
    for name in HARNESS_FILES:
        harness_digest.update((HARNESS_DIR / name).read_bytes())
    return ImageSpec(f"{ENV_IMAGE_REPO}:{env_name}",
                     f"{IMAGE_REPO}:{env_name}-h{harness_digest.hexdigest()[:6]}",
                     base_image, cutoff, requirements)


def resolve_base_image(python: str) -> str:
    """Exact tag behind python:<X.Y>-slim today, e.g. python:3.12.16-slim-trixie."""
    floating = f"docker.io/library/python:{python}-slim"
    podman("pull", "-q", floating)
    out = podman("run", "--rm", "--network=none", floating, "sh", "-c",
                 '. /etc/os-release; echo "$PYTHON_VERSION $VERSION_CODENAME"', text=True).stdout
    version, codename = out.split()
    return f"python:{version}-slim-{codename}"


def _build(args: list[str], what: str) -> None:
    proc = subprocess.run([*podman_cmd(), "build", *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"{what} build failed:\n{proc.stdout[-3000:]}\n{proc.stderr[-3000:]}")


def ensure_image(repo: GitRepo, instance: dict) -> str:
    """Build (once) the environment image and the harness layer; returns the harness tag."""
    spec = image_spec(repo, instance)
    with _build_lock:
        if podman("image", "exists", spec.tag, check=False).returncode == 0:
            return spec.tag
        if podman("image", "exists", spec.env_tag, check=False).returncode != 0:
            log.info("Building environment %s (first time only, takes a few minutes)", spec.env_tag)
            with tempfile.TemporaryDirectory() as ctx:
                req = Path(ctx) / environment.REQUIREMENTS_PATH
                req.parent.mkdir(parents=True)
                req.write_text(spec.requirements)
                _build(["-f", str(DOCKERFILE),
                        "--build-arg", f"BASE_IMAGE={spec.base_image}",
                        "--build-arg", f"REQUIREMENTS_CUTOFF={spec.cutoff}",
                        "-t", spec.env_tag, ctx], "environment image")
        _build(["--build-arg", f"BASE_IMAGE={spec.env_tag}", "-t", spec.tag, str(HARNESS_DIR)],
               "harness layer")
        log.info("Built %s", spec.tag)
    return spec.tag


def work_tar(test_patch: str, code_patch: str) -> bytes:
    """Tar archive with work/test.patch and work/code.patch (see entrypoint.sh)."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, content in [("work/test.patch", test_patch), ("work/code.patch", code_patch)]:
            data = content.encode()
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), 0o644, int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@dataclass
class RunResult:
    mode: str
    output: str
    apply_failed: str | None
    timed_out: bool
    seconds: float


def run_in_container(
    image: str, source_tar: bytes, test_patch: str, patch: str,
    labels: list[str], apply_code: bool, timeout: int, mode: str, memory: str,
) -> RunResult:
    name = f"django-bench-{mode}-{uuid.uuid4().hex[:8]}"
    stdin = source_tar + work_tar(test_patch, patch)
    cmd = [
        *podman_cmd(), "run", "--rm", "-i", "--name", name,
        "--network=none", f"--memory={memory}",
        "-e", f"APPLY_CODE={1 if apply_code else 0}",
        "-e", f"LABELS={' '.join(labels)}",
        image,
    ]
    start = time.monotonic()
    try:
        proc = subprocess.run(cmd, input=stdin, capture_output=True, timeout=timeout)
        out = proc.stdout.decode(errors="replace") + proc.stderr.decode(errors="replace")
        timed_out = False
    except subprocess.TimeoutExpired as exc:
        podman("rm", "-f", name, check=False)
        out = (exc.stdout or b"").decode(errors="replace") + "\n>>>>> TIMEOUT"
        timed_out = True
    failed = re.search(r">>>>> APPLY_FAILED (\S+)", out)
    return RunResult(mode, out, failed.group(1) if failed else None, timed_out,
                     round(time.monotonic() - start, 1))


# --- test selection & classification ------------------------------------------------


def test_labels(repo: GitRepo, head: str, test_files: list[str]) -> list[str]:
    """Runner labels for the test files a PR touched.

    tests/app/test_x.py   -> app.test_x
    tests/app/models.py   -> app            (support file: run the whole app)
    tests/runtests.py     -> (ignored)
    Deleted test modules are skipped.
    """
    labels: set[str] = set()
    for path in test_files:
        parts = path.removeprefix("tests/").split("/")
        if len(parts) < 2:
            continue
        is_module = path.endswith(".py") and parts[-1].startswith("test")
        if is_module:
            if not repo._succeeds("cat-file", "-e", f"{head}:{path}"):
                continue  # deleted by the PR
            labels.add(".".join(parts)[: -len(".py")])
        else:
            labels.add(parts[0])
    apps = {label for label in labels if "." not in label}
    return sorted(l for l in labels if "." not in l or l.split(".")[0] not in apps)


@dataclass
class Classification:
    fail_to_pass: list[str]
    pass_to_pass: list[str]
    pass_to_fail: list[str]
    flaky: list[str]


def classify(before: dict, after: dict, after2: dict) -> Classification:
    P = testlog.PASSED
    flaky = sorted(t for t in set(after) | set(after2) if (after.get(t) == P) != (after2.get(t) == P))
    f2p = sorted(t for t, s in after.items()
                 if s == P and t not in flaky and before.get(t, testlog.FAILED) in (testlog.FAILED, testlog.XPASS))
    p2p = sorted(t for t, s in after.items() if s == P and t not in flaky and before.get(t) == P)
    p2f = sorted(t for t, s in before.items() if s == P and after.get(t) != P)
    return Classification(f2p, p2p, p2f, flaky)


# --- per instance ---------------------------------------------------------------------


def validate_instance(
    repo: GitRepo, inst_dir: Path, logs_dir: Path, timeout: int, memory: str,
) -> dict:
    instance = json.loads((inst_dir / "instance.json").read_text())
    meta = json.loads((inst_dir / "meta.json").read_text())
    base, head = instance["base_commit"], meta["landed_commits"][-1]
    number = meta["pr_number"]

    labels = test_labels(repo, head, meta["files"]["tests"])
    result: dict = {
        "validated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "database": "spatialite" if any(l.startswith("gis_tests") for l in labels) else "sqlite",
        "test_labels": labels,
    }
    if not labels:
        return {**result, "status": "dropped", "reason": "no_test_labels"}

    image = ensure_image(repo, instance)
    result["image"] = image
    source_tar = subprocess.run(
        ["git", "--git-dir", str(repo.path), "archive", "--prefix=testbed/", base],
        capture_output=True, check=True,
    ).stdout

    runs: dict[str, RunResult] = {}
    pr_logs = logs_dir / inst_dir.name
    pr_logs.mkdir(parents=True, exist_ok=True)
    for mode, apply_code in [("before", False), ("after", True), ("after2", True)]:
        log.info("PR #%d: %s run (%s)", number, mode, " ".join(labels))
        run = run_in_container(image, source_tar, instance["test_patch"], instance["patch"],
                               labels, apply_code, timeout, mode, memory)
        (pr_logs / f"{mode}.log").write_text(run.output)
        runs[mode] = run
        if run.apply_failed:
            return {**result, "status": "dropped", "reason": f"apply_failed_{run.apply_failed}"}
        if run.timed_out:
            return {**result, "status": "dropped", "reason": f"timeout_{mode}"}

    parsed = {mode: testlog.parse(r.output) for mode, r in runs.items()}
    cls = classify(parsed["before"], parsed["after"], parsed["after2"])
    detected = interfaces.detect(instance["patch"], instance["test_patch"])
    missing = relevant_missing_names(testlog.missing_names(runs["before"].output), instance["patch"])

    result.update({
        "run_seconds": {m: r.seconds for m, r in runs.items()},
        "counts": {m: _count(p) for m, p in parsed.items()},
        "before_load_errors": testlog.load_errors(runs["before"].output),
        "after_load_errors": testlog.load_errors(runs["after"].output),
        "pass_to_fail": cls.pass_to_fail,
        "flaky": cls.flaky,
        "new_interfaces": detected["new_interfaces"],
        "asserted_messages": detected["asserted_messages"],
        "before_missing_names": missing,
        "interface_dependent": bool(detected["new_interfaces"] or detected["asserted_messages"] or missing),
    })

    if not parsed["after"]:
        reason = "after_run_no_tests"
    elif cls.flaky:
        reason = "flaky"
    elif cls.pass_to_fail:
        reason = "pass_to_fail"
    elif not cls.fail_to_pass:
        all_skipped = all(s == testlog.SKIPPED for s in parsed["after"].values())
        reason = "empty_f2p_all_skipped" if all_skipped else "empty_f2p"
    else:
        reason = None

    instance["FAIL_TO_PASS"] = cls.fail_to_pass if reason is None else []
    instance["PASS_TO_PASS"] = cls.pass_to_pass if reason is None else []
    (inst_dir / "instance.json").write_text(json.dumps(instance, indent=2) + "\n", encoding="utf-8")

    status = {"status": "valid"} if reason is None else {"status": "dropped", "reason": reason}
    return {**result, **status,
            "num_fail_to_pass": len(cls.fail_to_pass), "num_pass_to_pass": len(cls.pass_to_pass)}


def relevant_missing_names(names: list[str], patch: str) -> list[str]:
    """Keep only names the gold patch introduces (tests may import missing modules on purpose)."""
    added = "\n".join(l for l in patch.splitlines() if l.startswith("+") and not l.startswith("+++"))
    return [n for n in names if re.search(rf"\b{re.escape(n.rsplit('.', 1)[-1])}\b", added)]


def _count(parsed: dict[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for status in parsed.values():
        counts[status] = counts.get(status, 0) + 1
    return counts


def _save_validation(inst_dir: Path, validation: dict) -> None:
    meta_path = inst_dir / "meta.json"
    meta = json.loads(meta_path.read_text())
    meta["validation"] = validation
    meta_path.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")


# --- CLI ------------------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="django-bench-validate",
        description="Stage 2: run tests in Podman and fill FAIL_TO_PASS / PASS_TO_PASS.",
    )
    parser.add_argument("--dataset", type=Path, default=Path("dataset"))
    parser.add_argument("--repo-cache", type=Path, default=Path(".cache/django.git"))
    parser.add_argument("--logs", type=Path, default=Path("logs"),
                        help="Where raw test output is written (default: ./logs).")
    parser.add_argument("--only", type=int, nargs="+", metavar="PR",
                        help="Validate only these PR numbers.")
    parser.add_argument("--workers", type=int, default=2,
                        help="Instances validated in parallel (default: 2).")
    parser.add_argument("--timeout", type=int, default=1800,
                        help="Seconds per container run (default: 1800).")
    parser.add_argument("--memory", default="1500m", help="Memory limit per container.")
    parser.add_argument("--force", action="store_true",
                        help="Re-validate instances that already have a validation result.")
    parser.add_argument("-v", "--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")

    # Clones django/django on first use (e.g. on a fresh machine) and fetches main.
    repo = GitRepo.ensure(args.repo_cache, REPO_URL, BRANCH)
    dirs = sorted(args.dataset.glob("django-PR-*"), key=lambda p: int(p.name.rsplit("-", 1)[1]))
    if args.only:
        wanted = {f"django-PR-{n}" for n in args.only}
        dirs = [d for d in dirs if d.name in wanted]
    if not args.force:
        dirs = [d for d in dirs
                if "validation" not in json.loads((d / "meta.json").read_text())]
    log.info("Validating %d instances", len(dirs))
    if not dirs:
        return

    # Record the environment fields, then build images up front (serially) so
    # parallel workers don't race on them. An environment keeps the base image
    # recorded by any instance already using it; a new one gets today's exact tag.
    known: dict[tuple[str, str], str] = {}
    for d in args.dataset.glob("django-PR-*"):
        inst = json.loads((d / "instance.json").read_text())
        if "base_image" in inst:
            known.setdefault((inst["python_version"], inst["requirements_cutoff"]), inst["base_image"])
    for d in dirs:
        path = d / "instance.json"
        inst = environment.with_environment_fields(json.loads(path.read_text()), repo)
        if "base_image" not in inst:
            key = (inst["python_version"], inst["requirements_cutoff"])
            if key not in known:
                known[key] = resolve_base_image(inst["python_version"])
                log.info("New environment %s: base image %s", key, known[key])
            inst = environment.with_environment_fields({**inst, "base_image": known[key]}, repo)
        path.write_text(json.dumps(inst, indent=2) + "\n", encoding="utf-8")
        ensure_image(repo, inst)

    def work(d: Path) -> tuple[Path, dict]:
        try:
            return d, validate_instance(repo, d, args.logs, args.timeout, args.memory)
        except Exception as exc:  # keep going; record the error
            log.exception("%s failed", d.name)
            return d, {"status": "error", "reason": str(exc)[-1000:],
                       "validated_at": datetime.now(UTC).isoformat(timespec="seconds")}

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for fut in as_completed([pool.submit(work, d) for d in dirs]):
            d, validation = fut.result()
            _save_validation(d, validation)
            log.info("%s -> %s %s (F2P=%s, P2P=%s)", d.name, validation["status"],
                     validation.get("reason", ""), validation.get("num_fail_to_pass", "-"),
                     validation.get("num_pass_to_pass", "-"))

    write_report(args.dataset)


def write_report(dataset: Path) -> None:
    rows = []
    for d in sorted(dataset.glob("django-PR-*")):
        v = json.loads((d / "meta.json").read_text()).get("validation")
        if v:
            rows.append({"instance": d.name, "status": v["status"], "reason": v.get("reason"),
                         "f2p": v.get("num_fail_to_pass"), "p2p": v.get("num_pass_to_pass"),
                         "interface_dependent": v.get("interface_dependent")})
    summary: dict[str, int] = {}
    for r in rows:
        key = r["status"] if r["status"] == "valid" else f"{r['status']}:{r['reason']}"
        summary[key] = summary.get(key, 0) + 1
    (dataset / "_validate_report.json").write_text(
        json.dumps({"summary": summary, "instances": rows}, indent=2) + "\n")
    print(json.dumps(summary, indent=2))
