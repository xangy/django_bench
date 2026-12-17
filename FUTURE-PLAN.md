# Future plan

Work beyond this repository's scope (generating the dataset). Moved here from
README.md.

## Using the export in an evaluation project

An evaluator does the following for each instance:

1. Builds the exported `Dockerfile` with the Django source at `base_commit` as the
   build context, passing the record's `base_image` and `requirements_cutoff`.
   Instances with the same values can reuse one image.
2. Loads the source tree into the container, applies `test_patch` and the model's
   patch, and runs `runtests.py`.
3. Scores the result against `FAIL_TO_PASS` / `PASS_TO_PASS`, under the
   conditions listed in the bundle README.

## Extending to other repositories (e.g. Jira + a private repo)

The pipeline is generic; the Django-specific parts are isolated:

| concern | Django today | where to change |
|---|---|---|
| repository & branch | `django/django`, `main` | `REPO`, `REPO_URL`, `BRANCH` in `collect.py` |
| PR access | public API, optional token | `github.py`; a private repo needs a token with read access to contents and pull requests. Clone with a credential helper or `http.extraHeader`, not a token in the URL (it would be saved in the clone's config) |
| issue reference in PR/commits | `Fixed #N` / `Refs #N` | `ticket_refs()` in `collect.py`; for Jira, keys like `ABC-123` (`[A-Z][A-Z0-9]+-\d+`), also in branch names |
| issue text | Trac CSV export | `fetch_ticket()` / `build_problem_statement()` in `problems.py`; Jira: `GET /rest/api/2/issue/{key}?fields=summary,description` (v2 returns wiki text; v3 returns Atlassian Document Format JSON that needs converting) |
| source vs test files | `django/**/*.py` vs `tests/**/*.py` | `classify()` and the checks in `build_instance()` |
| version | `django/__init__.py` | `django_version()` |
| test environment | `harness/Dockerfile` (exported), `harness/django/` (validation layer) | a Dockerfile for the repo's dependencies, plus its own `run_tests.sh`; `environment.py` for how the dependency file and cutoff are found |
| test selection | files -> `runtests.py` labels | `test_labels()` in `validate.py` |
| test output parsing | unittest `-v 2` | `testlog.py`; a pytest repo would parse `pytest -rA` output instead |

Everything else (landing detection, diff split, before/after/flaky runs,
classification, interface detection, export) carries over unchanged.
