#!/usr/bin/env bash
# The filesystem inside a LUKS volume, against stubs: made only in an empty
# volume and only with luks_format. Needs ansible-playbook only.
# Run from the repo root: bash tests/luks_inside_e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export ANSIBLE_CONFIG="$PWD/ansible.cfg" ANSIBLE_ROLES_PATH="$PWD/roles"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
export STUB_STATE="$T" PATH="$PWD/tests/luks_inside_stub:$PATH"
: > "$T/log"; : > "$T/inside"
run() { ansible-playbook -i localhost, tests/luks_inside.yml "$@" >"$T/out" 2>&1; }
ok() { run "$@" || { cat "$T/out"; echo "FAIL: expected success: $*"; exit 1; }; }
bad() { ! run "$@" || { cat "$T/out"; echo "FAIL: expected failure: $*"; exit 1; }; }
made() {
  n="$(grep -c '^mkfs' "$T/log" || true)"
  [ "$n" = "$1" ] || { cat "$T/out"; echo "FAIL: mkfs ran $n times, expected $1"; exit 1; }
}

echo "1 empty volume without luks_format: refused, nothing made"
bad -e luks_format=false; made 0

echo "2 luks_format with --skip-tags luks_format: nothing made"
ok -e luks_format=true --skip-tags luks_format; made 0

echo "3 empty volume with luks_format: made once"
ok -e luks_format=true; made 1

echo "4 a filesystem is there: left alone, with or without luks_format"
ok -e luks_format=true; ok; made 1

echo "5 a partition table inside is not empty: left alone"
echo gpt > "$T/inside"
ok -e luks_format=true; made 1

echo OK
