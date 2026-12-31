#!/usr/bin/env bash
# roles/proxmox_snapshot against a fake Proxmox API on 127.0.0.1: what it
# takes, what it prunes and what it leaves alone. Needs ansible-playbook and
# python3 only. Run from the repo root: bash tests/snapshot_e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export ANSIBLE_CONFIG="$PWD/ansible.cfg" ANSIBLE_ROLES_PATH="$PWD/roles"
# No proxy between the role and the fake. On macOS this also keeps the forked
# ansible worker from looking up the system proxy, which can crash it.
export no_proxy='*' NO_PROXY='*'
T="$(mktemp -d)"
pid=""
trap 'if [ -n "$pid" ]; then kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true; fi; rm -rf "$T"' EXIT
python3 tests/snapshot_fake_api.py "$T" &
pid=$!
tries=0
while [ ! -f "$T/port" ]; do
  tries=$((tries + 1))
  if [ "$tries" -gt 50 ]; then echo "FAIL: the fake API did not start"; exit 1; fi
  sleep 0.2
done
url="http://127.0.0.1:$(cat "$T/port")"

# Names which are not this role's to prune, "cix-" shares only the letters.
others="manual cix-20000101-000000 patch-20000101-000000"
seed() {
  printf '%s\n' "$@" > "$T/snapshots"
  : > "$T/log"
}
# Five old ones, out of order: the role has to sort them itself.
seed_five() {
  # shellcheck disable=SC2086
  seed ci-20000103-000000 ci-20000101-000000 $others ci-20000105-000000 \
    ci-20000102-000000 ci-20000104-000000
}
ok() {
  ansible-playbook -i snapshot-test, tests/snapshot.yml -e "proxmox_api_url=$url" \
    -e proxmox_snapshot_keep=3 "$@" >"$T/out" 2>&1 \
    || { cat "$T/out"; echo "FAIL: expected success: $*"; exit 1; }
}
fail() {
  cat "$T/out" "$T/log"
  echo "FAIL: $*"
  echo "snapshots:"
  cat "$T/snapshots"
  exit 1
}
calls() {
  n="$(grep -c "^$1 " "$T/log" || true)"
  [ "$n" = "$2" ] || fail "$n $1 calls, expected $2"
}
# The seeded names are from 2000, so a later year is one the role just took.
old_left() {
  want="$(printf '%s\n' "$@" | sort)"
  got="$(grep -v '^ci-20[2-9]' "$T/snapshots" | sort)"
  [ "$got" = "$want" ] || fail "old snapshots left are not: $*"
}
taken() {
  n="$(grep -c '^ci-20[2-9][0-9]\{5\}-[0-9]\{6\}$' "$T/snapshots" || true)"
  [ "$n" = "$1" ] || fail "$n new snapshots, expected $1"
}

echo "1 the whole role: one taken, the newest 3 with the prefix left, others untouched"
seed_five
ok -e from=main
calls POST 1; calls DELETE 3; taken 1
# shellcheck disable=SC2086
old_left ci-20000104-000000 ci-20000105-000000 $others

echo "2 proxmox_snapshot_prune=false: one taken, nothing deleted"
seed_five
ok -e from=main -e proxmox_snapshot_prune=false
calls POST 1; calls DELETE 0; taken 1
# shellcheck disable=SC2086
old_left ci-20000101-000000 ci-20000102-000000 ci-20000103-000000 \
  ci-20000104-000000 ci-20000105-000000 $others

echo "3 prune.yml alone: prunes, takes nothing"
seed_five
ok -e from=prune.yml
calls POST 0; calls DELETE 2; taken 0
# shellcheck disable=SC2086
old_left ci-20000103-000000 ci-20000104-000000 ci-20000105-000000 $others

echo "4 fewer than keep: nothing deleted"
# shellcheck disable=SC2086
seed ci-20000101-000000 $others
ok -e from=main
calls POST 1; calls DELETE 0; taken 1
# shellcheck disable=SC2086
old_left ci-20000101-000000 $others
# shellcheck disable=SC2086
seed ci-20000101-000000 ci-20000102-000000 $others
ok -e from=prune.yml
calls DELETE 0

echo OK
