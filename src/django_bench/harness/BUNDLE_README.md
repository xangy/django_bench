# django-bench dataset

Benchmark instances built from merged `django/django` pull requests.

| File | Contents |
| --- | --- |
| `dataset.jsonl` | One instance per line. |
| `Dockerfile` | The test environment, built with `docker build` or `podman build`. |

## Instance fields

`instance_id`, `repo`, `issue_id`, `base_commit`, `problem_statement`, `version`,
`python_version`, `requirements_cutoff`, `base_image`, `issue_url`, `pr_url`, `patch` (reference
solution), `test_patch` (tests, applied only when grading), `created_at`,
`FAIL_TO_PASS`, `PASS_TO_PASS`.

## Building the environment

The build context needs `tests/requirements/py3.txt` from the instance's
`base_commit`. The Django source tree at that commit works as the context. The two
build arguments come from the record:

```sh
docker build -f Dockerfile \
  --build-arg BASE_IMAGE="$base_image" \
  --build-arg REQUIREMENTS_CUTOFF="$requirements_cutoff" \
  -t django-env:<name> <context>
```

- **Requirements cutoff.** pip installs only package versions that were on PyPI
  at `requirements_cutoff`, which is when `py3.txt` last changed. A rebuild
  therefore gets the same versions that were used to produce the labels.
- **Base image.** `base_image` is an exact tag such as `python:3.12.16-slim-trixie`.
  It fixes the Python patch release and the Debian release, and with them the
  GDAL, PROJ and SpatiaLite versions. Only Debian security updates can differ
  between rebuilds. `python_version` is the minimum version from Django's
  `pyproject.toml`, for information.
- **Sharing images.** Instances whose base commits have the same `py3.txt`,
  `base_image` and `requirements_cutoff` can share one image.
- **What the image contains.** Only the environment: Python, Django's test
  dependencies, the SpatiaLite and GDAL libraries, `git`, and the non-root user
  `bench`. There's no Django source and no entrypoint.

## Grading conditions

The `FAIL_TO_PASS` and `PASS_TO_PASS` labels were produced under these
conditions. Reproduce them when grading.

1. Use the source tree at `base_commit`; no git history is needed.
2. Apply `test_patch`.
3. Apply the candidate patch, but leave out its changes to files that
   `test_patch` touches. This stops a patch from changing the tests it is graded on.
4. From `tests/`, run as the user `bench` with no network:

   ```sh
   PYTHONPATH=<source> python runtests.py --settings=test_sqlite --parallel=1 --noinput -v 2 \
     <FAIL_TO_PASS and PASS_TO_PASS test ids>
   ```

   For ids under `gis_tests`, use SpatiaLite settings instead. Copy
   `test_sqlite.py`, replace `django.db.backends.sqlite3` with
   `django.contrib.gis.db.backends.spatialite`, and pass that module as
   `--settings`.
5. The output is standard unittest verbose output (`test_x (module.Class.test_x) ... ok`).
   The instance is resolved when every `FAIL_TO_PASS` and every `PASS_TO_PASS`
   test passes.
