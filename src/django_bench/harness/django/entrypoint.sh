#!/bin/bash
# Reads concatenated tar archives from stdin and runs the tests as `bench`.
#
# stdin must contain (in any order, as separate tar archives back to back):
#   testbed/...           source tree at base_commit (e.g. `git archive --prefix=testbed/ <sha>`)
#   work/test.patch       test patch (applied first)
#   work/code.patch       code patch: gold patch or model patch (applied if APPLY_CODE=1)
set -euo pipefail
mkdir -p /testbed /work
tar -xi -C /            # -i: keep reading past the end of the first archive
chown -R bench:bench /testbed /work
exec runuser -u bench -- /usr/local/bin/run_tests.sh
