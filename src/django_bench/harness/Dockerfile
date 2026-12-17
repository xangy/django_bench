# Test environment for django/django benchmark instances (docker build / podman build).
#
# Build context: a directory containing tests/requirements/py3.txt from the
# instance's base_commit (the Django source tree at base_commit works; only that
# file is copied). Both build args come from the instance record:
#
#   docker build -f Dockerfile \
#     --build-arg BASE_IMAGE=<base_image> \
#     --build-arg REQUIREMENTS_CUTOFF=<requirements_cutoff> \
#     -t <tag> <context>
#
# The image contains no Django source; tests run as the unprivileged user `bench`.
# BASE_IMAGE is an exact tag such as python:3.12.16-slim-trixie, which fixes the
# Python patch release and the Debian release (and with it GDAL/PROJ/SpatiaLite).
ARG BASE_IMAGE
FROM docker.io/library/${BASE_IMAGE}

ARG REQUIREMENTS_CUTOFF
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1 PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 LANG=C.UTF-8 LC_ALL=C.UTF-8

# git: `git apply` for patches (no repository needed). build-essential and
# libmemcached-dev: wheels for pylibmc/pywatchman. GDAL/PROJ/SpatiaLite: gis_tests.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git build-essential libmemcached-dev zlib1g-dev \
      binutils gdal-bin libproj-dev libsqlite3-mod-spatialite \
 && rm -rf /var/lib/apt/lists/*

# pip >= 26.3 provides --uploaded-prior-to: only packages that existed on PyPI
# when py3.txt was last changed are installed, so rebuilds give the same versions.
COPY tests/requirements/py3.txt /tmp/py3.txt
RUN test -n "$REQUIREMENTS_CUTOFF" || { echo "REQUIREMENTS_CUTOFF build arg is required" >&2; exit 1; } \
 && pip install pip==26.3.1 \
 && pip install --uploaded-prior-to="$REQUIREMENTS_CUTOFF" -r /tmp/py3.txt \
 && pip freeze > /etc/django-bench-packages.txt

RUN useradd --create-home bench
USER bench
