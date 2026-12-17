# django-bench

Builds SWE-bench style evaluation instances from merged `django/django` pull requests.

## Setup

```sh
uv sync
```

### GitHub token

Stage 1 calls the GitHub API. Without a token GitHub allows only 60 requests per
hour, which isn't enough to crawl; with one it allows 5,000.

1. Create a personal access token, following GitHub's guide:
   [Managing your personal access tokens](https://docs.github.com/en/authentication/keeping-your-account-and-data-secure/managing-your-personal-access-tokens).
   A fine-grained token with **Public repositories (read-only)** access and no
   extra permissions is enough, since `django/django` is public.
2. Make it available in one of two ways:

   **Option A: export it in your shell**

   ```sh
   export GITHUB_TOKEN=<your-token>
   ```

   **Option B: put it in a `.env` file in the project root**

   ```sh
   cp .env.example .env
   # then edit .env:
   GITHUB_TOKEN=<your-token>
   ```

   `.env` is git-ignored, so the token isn't committed.

If both are set, the value in `.env` wins over the exported one. If GitHub
rejects the token, the collector stops with a "401 Bad credentials" message;
check both places.

Stages 2 and 3 don't use the token.

## Stage 1: collect instances

```sh
uv run django-bench                   # PRs merged in the last 3 months, newest first
uv run django-bench --limit 25        # stop once 25 instances exist
uv run django-bench --since 2026-10-01
uv run django-bench --until 2026-12-17T19:56:12Z   # only PRs merged before this time
uv run django-bench --force           # rebuild existing instance directories
```

To re-create the current dataset from scratch (the same 25 PRs: 21 valid,
4 dropped), run stage 1 with the window and limit it was collected with, then
stages 2 and 3 and the export:

```sh
uv run django-bench --since 2026-09-17 --until 2026-12-17T19:56:12Z --limit 25
uv run django-bench-validate
uv run django-bench-problems
uv run django-bench-export
```

`--until` is the time the dataset was collected. Without it the window ends now,
so PRs merged since then are picked up first and the set changes.
`_collect_report.json` records `since`, `until` and `limit` of each run.

On first run a bare clone of Django is created in `.cache/django.git`. Diffs,
`base_commit` and `version` are taken from it, not from the API.

A PR is accepted when it:

- was merged into `main` within the window,
- changes Django source (`django/**/*.py`) **and** tests (`tests/**/*.py`),
- references a Trac ticket (`Fixed #N` preferred, otherwise `Refs #N`).

Output, one directory per PR:

```
dataset/
├── _collect_report.json          # accepted / skipped (with reasons) / errors
└── django-PR-{pr_number}/
    ├── instance.json             # benchmark record (schema below)
    ├── tests.patch               # same content as instance["test_patch"]
    └── meta.json                 # provenance: landed commits, files, ticket refs
```

`instance.json`:

| field | source |
|---|---|
| `instance_id` | `django__django-{pr_number}` |
| `issue_id`, `issue_url` | Trac ticket from PR title / commit messages |
| `base_commit` | parent of the first commit the PR landed on `main` |
| `version` | `django/__init__.py` at `base_commit` (e.g. `6.2`) |
| `patch` | landed diff excluding `tests/` and `docs/` |
| `test_patch` | landed diff of `tests/` |
| `created_at` | PR creation time |
| `problem_statement` | empty after stage 1; filled from the Trac ticket by stage 3 |
| `FAIL_TO_PASS`, `PASS_TO_PASS` | empty after stage 1; filled by stage 2 (test execution) |

## Stage 2: validate with tests (Podman)

Requires Podman. On macOS, start the VM first with `podman machine start`.

```sh
uv run django-bench-validate                 # all instances not yet validated
uv run django-bench-validate --only 22427    # specific PRs
uv run django-bench-validate --force         # re-run everything
```

The first run clones Django into `.cache/django.git` if it isn't there yet.

Optional: on macOS, `podman` reaches the Podman VM over SSH. If SSH isn't
available, for example in a sandbox without access to `~/.ssh`, point it at the
VM's API socket instead. Podman is then called with `--remote`:

```sh
export CONTAINER_HOST=unix://$(podman machine inspect --format '{{.ConnectionInfo.PodmanSocket.Path}}')
```

Stage 2 first adds two fields to each `instance.json`. Both are read from
`base_commit`, and stage 1 also writes them for new instances:

- `python_version`: the minimum Python version in `pyproject.toml`'s `requires-python`.
- `requirements_cutoff`: the commit date (UTC) of the last change to
  `tests/requirements/py3.txt`.

It also adds `base_image`, the exact Python image tag the environment is built
from (e.g. `python:3.12.16-slim-trixie`). It fixes the Python patch release and
the Debian release. An instance whose `python_version` and `requirements_cutoff`
match an instance that already has a `base_image` reuses that tag. Otherwise the
tag is looked up once, from what `python:<python_version>-slim` points to at that
moment, and recorded.

Then it builds two images:

| image | built from | contents |
|---|---|---|
| `localhost/django-bench-env:<base tag>-<cutoff date>-<hash>` | `src/django_bench/harness/Dockerfile` (the same file that is exported) | `base_image`, the base commit's `py3.txt` installed with `pip --uploaded-prior-to=<requirements_cutoff>`, GIS libraries for SpatiaLite, user `bench` |
| `localhost/django-bench:<same>-h<hash>` | `src/django_bench/harness/django/Containerfile` | the environment image plus this project's validation scripts (not exported) |

The validation scripts are in `src/django_bench/harness/django/`:

| file | role |
|---|---|
| `entrypoint.sh` | unpacks the tar stream from stdin into `/testbed` and `/work`, drops to user `bench` |
| `run_tests.sh` | applies `work/test.patch`, then `work/code.patch` (if `APPLY_CODE=1`, skipping its changes to files the test patch owns), runs `runtests.py -v 2 $LABELS` |

The environment image hash covers the Dockerfile, base image, cutoff and
`py3.txt` content. Base commits that share all four share one image, and editing
any of these files triggers a rebuild. Installed package versions are recorded in
`/etc/django-bench-packages.txt` inside the image.

Each instance gets three container runs (`--network=none`, nothing mounted; the
source tree and patches are streamed in on stdin, tests run as a non-root user):

| run | state |
|---|---|
| `before` | `base_commit` + `test_patch` |
| `after` | `base_commit` + `test_patch` + `patch` |
| `after2` | same as `after` (flakiness check) |

Only the test modules touched by `test_patch` are run (support files such as
`models.py` or `urls.py` run their whole app).

- `FAIL_TO_PASS`: failed / errored / missing in `before`, passed in `after`
- `PASS_TO_PASS`: passed in both
- dropped: patch doesn't apply, empty `FAIL_TO_PASS`, any pass→fail, or flaky

Results go to `instance.json` (`FAIL_TO_PASS` / `PASS_TO_PASS`, as runner labels
like `app.tests.Class.test_method`), `meta.json["validation"]` (status, drop
reason, counts, interface-dependence flags) and `dataset/_validate_report.json`.
Raw test output is in `logs/django-PR-{number}/{before,after,after2}.log`.

`meta.json["validation"]["interface_dependent"]` is true when the hidden tests use
names the gold patch introduces (`new_interfaces`), assert exact messages from it
(`asserted_messages`), or failed in `before` on a missing name. These instances
need that interface spelled out in the problem statement.

## Stage 3: problem statements (Trac)

```sh
uv run django-bench-problems            # fill empty problem statements
uv run django-bench-problems --force    # refetch all
```

`problem_statement` = Trac ticket summary + description (`issue_id`), wiki markup
kept, comments excluded. Ticket metadata is saved in `meta.json["trac_ticket"]`.

For `interface_dependent` instances (the tests use new names or check exact
messages from the gold patch), an "Interface requirements:" section is generated
and appended. It has two parts:

- **New names**, with their class and file, e.g. `` `Query.extra_select_mask` (django/db/models/sql/query.py) ``.
- **Messages**, each as its template from the gold patch plus up to two concrete
  examples from the tests.

The generated text is also saved in `meta.json["interface_section"]`.
`meta.json["problem_statement_check"]` lists which names and messages the final
statement mentions. The run ends with a summary line, and prints a `WARNING` line
for any instance where something is still missing.

## Export: dataset + test environment for other projects

```sh
uv run django-bench-export                      # valid instances -> dist/django-bench/
uv run django-bench-export --include-dropped    # include instances that failed validation
```

```
dist/django-bench/
├── dataset.jsonl   one instance per line (including python_version, requirements_cutoff, base_image)
├── Dockerfile      test environment (docker build / podman build)
└── README.md       build args, grading conditions, pass rule
```

The evaluator supplies the Django source at `base_commit`, uses it as the build
context, and decides how code and patches get into the container. The
validation scripts are not exported. Planned work beyond dataset generation is in `FUTURE-PLAN.md`.
