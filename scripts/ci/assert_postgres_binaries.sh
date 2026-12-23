#!/usr/bin/env bash
# Fail unless the initdb/pg_ctl/psql on PATH are the expected PostgreSQL major.
# Used by jobs that start a throwaway local cluster instead of a service container.
set -euo pipefail

expected="${EXPECTED_PG_MAJOR:?EXPECTED_PG_MAJOR is required}"
expected_major="${expected%%.*}"
expected_minor=""
if [[ "${expected}" == *.* ]]; then
  expected_minor="${expected#*.}"
  expected_minor="${expected_minor%%.*}"
fi

for tool in initdb pg_ctl psql; do
  version_line="$("${tool}" --version)"
  echo "${tool}: $(command -v "${tool}") -> ${version_line}"
  actual_major="$(sed -E 's/^[^0-9]*([0-9]+).*/\1/' <<<"${version_line}")"
  if [[ "${actual_major}" != "${expected_major}" ]]; then
    echo "Expected PostgreSQL ${expected_major} for ${tool}, got ${actual_major}" >&2
    exit 1
  fi
  if [[ -n "${expected_minor}" ]]; then
    actual_minor="$(sed -E 's/^[^0-9]*[0-9]+\.([0-9]+).*/\1/' <<<"${version_line}")"
    if [[ "${actual_minor}" -lt "${expected_minor}" ]]; then
      echo "Expected PostgreSQL >= ${expected_major}.${expected_minor} for ${tool}, got ${actual_major}.${actual_minor}" >&2
      exit 1
    fi
  fi
done
