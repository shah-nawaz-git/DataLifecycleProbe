#!/bin/sh
# Fixture-only credentials for a disposable local environment.
set -eu
mc alias set local "http://minio:9000" "$ROOT" "$PASS"
mc mb --ignore-existing local/lifecycle-fixtures
mc admin user add local probe-readonly probe-readonly-password || true
mc admin policy attach local readonly --user probe-readonly || true
