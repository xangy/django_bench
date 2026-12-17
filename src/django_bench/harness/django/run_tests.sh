#!/bin/bash
# Apply patches to /testbed and run Django's test runner on $LABELS.
#
# Environment:
#   LABELS      space-separated runtests.py labels, e.g. "annotations.tests gis_tests.geos_tests"
#   APPLY_CODE  1 to apply /work/code.patch after /work/test.patch, 0 to skip it
#
# Output markers (stdout):
#   >>>>> APPLY_FAILED test_patch|patch   a patch did not apply (exit 90/91)
#   >>>>> START TESTS settings=<module>    runtests.py output follows (-v 2)
#   >>>>> END TESTS rc=<code>             runtests.py exit code
set -uo pipefail
: "${LABELS:?LABELS is required}"
APPLY_CODE="${APPLY_CODE:-1}"
cd /testbed

echo ">>>>> APPLY test_patch"
git apply -v /work/test.patch || { echo ">>>>> APPLY_FAILED test_patch"; exit 90; }

if [ "$APPLY_CODE" = "1" ]; then
  echo ">>>>> APPLY patch"
  # Changes the code patch makes to files that the test patch owns are dropped,
  # so a (model) patch cannot alter the tests it is graded on.
  excludes=()
  while read -r path; do
    excludes+=("--exclude=$path")
  done < <(sed -n 's#^diff --git a/\(.*\) b/.*#\1#p' /work/test.patch)
  if [ -s /work/code.patch ]; then
    git apply -v "${excludes[@]}" /work/code.patch || { echo ">>>>> APPLY_FAILED patch"; exit 91; }
  fi
fi

cd tests
SETTINGS=test_sqlite
# gis_tests refuse to run without a spatial backend; SpatiaLite keeps it SQLite.
if [[ " $LABELS " == *" gis_tests"* ]]; then
  sed 's/django\.db\.backends\.sqlite3/django.contrib.gis.db.backends.spatialite/' test_sqlite.py > test_spatialite.py
  SETTINGS=test_spatialite
fi

echo ">>>>> START TESTS settings=$SETTINGS"
# shellcheck disable=SC2086  # LABELS is intentionally word-split
PYTHONPATH=/testbed python runtests.py --settings="$SETTINGS" --parallel=1 --noinput -v 2 $LABELS 2>&1
rc=$?
echo ">>>>> END TESTS rc=$rc"
exit 0
