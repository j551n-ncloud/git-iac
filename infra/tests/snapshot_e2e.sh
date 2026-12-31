#!/usr/bin/env bash
# roles/proxmox_snapshot against a fake Proxmox API on 127.0.0.1: what it
# takes, what it prunes and what it leaves alone. Then the real
# ../deploy/playbooks/deploy.yml with stub stack roles: when it prunes which
# host. Needs ansible-playbook and python3 only.
# Run from the repo root: bash tests/snapshot_e2e.sh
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

# The second part needs deploy/ next to infra/. A project which holds infra/
# alone does not have it.
deploy="$PWD/../deploy"
if [ ! -f "$deploy/playbooks/deploy.yml" ]; then
  echo "SKIP deploy.yml part: no ../deploy/playbooks/deploy.yml next to this folder"
  echo OK
  exit 0
fi
# deploy/ with its own config and its own copy of the role. Only the two
# stack roles are stubs, found first.
export ANSIBLE_CONFIG="$deploy/ansible.cfg" ANSIBLE_ROLES_PATH="$T/stubs:$deploy/roles"
mkdir -p "$T/stubs/docker_stack/tasks" "$T/stubs/git_stack/tasks"
# The stub notes each deploy in the log of the API calls, which gives the
# order of both. It fails for the hosts in broken_hosts.
cat > "$T/stubs/docker_stack/tasks/main.yml" <<'YAML'
---
- name: Note the deploy
  ansible.builtin.shell: echo "DEPLOY {{ inventory_hostname }}" >> "{{ api_log }}"
  changed_when: true

- name: A broken deploy
  ansible.builtin.fail:
    msg: stub deploy failed
  when: inventory_hostname in broken_hosts.split(',')
YAML
printf -- '---\n[]\n' > "$T/stubs/git_stack/tasks/main.yml"
cat > "$T/hosts.yml" <<'YAML'
all:
  vars:
    ansible_connection: local
    proxmox_node: stubnode
  hosts:
    host-a:
      proxmox_vmid: 101
      stacks: [{name: web}]
    host-b:
      proxmox_vmid: 102
      stacks: [{name: web}]
YAML
five="ci-20000103-000000 ci-20000101-000000 ci-20000105-000000 ci-20000102-000000 ci-20000104-000000"
seed_hosts() {
  for vmid in 101 102; do
    # shellcheck disable=SC2086
    printf '%s\n' $five $others > "$T/snapshots-$vmid"
  done
  : > "$T/log"
}
run_deploy() {
  ansible-playbook -i "$T/hosts.yml" "$deploy/playbooks/deploy.yml" \
    -e "proxmox_api_url=$url" -e 'proxmox_api_token_id=test@pam!stub' \
    -e proxmox_api_token_secret=stub-secret -e snapshot_before_deploy=true \
    -e "api_log=$T/log" -e "broken_hosts=$1" >"$T/out" 2>&1
}
host_fail() {
  cat "$T/out" "$T/log"
  echo "FAIL: $*"
  exit 1
}
# host_is NAME VMID DELETES OLD...: one new snapshot, that many DELETE calls,
# none of them before the deploy of this host, and these old ones left.
host_is() {
  name="$1" vmid="$2" deletes="$3"
  shift 3
  file="$T/snapshots-$vmid"
  n="$(grep -c '^ci-20[2-9][0-9]\{5\}-[0-9]\{6\}$' "$file" || true)"
  [ "$n" = 1 ] || host_fail "$name: $n new snapshots, expected 1"
  n="$(grep -c "^DELETE .*/lxc/$vmid/" "$T/log" || true)"
  [ "$n" = "$deletes" ] || host_fail "$name: $n DELETE calls, expected $deletes"
  deployed="$(grep -n "^DEPLOY $name\$" "$T/log" | cut -d: -f1 || true)"
  [ -n "$deployed" ] || host_fail "$name: no deploy ran"
  first="$(grep -n "^DELETE .*/lxc/$vmid/" "$T/log" | sed -n '1s/:.*//p' || true)"
  if [ -n "$first" ] && [ "$first" -lt "$deployed" ]; then
    host_fail "$name: a DELETE came before its deploy"
  fi
  want="$(printf '%s\n' "$@" | sort)"
  got="$(grep -v '^ci-20[2-9]' "$file" | sort)"
  [ "$got" = "$want" ] || host_fail "$name: old snapshots left are not: $*"
}

echo "5 deploy.yml, one host fails: it keeps all, the other is pruned to the newest 3"
seed_hosts
if run_deploy host-a; then host_fail "the run succeeded with a broken host"; fi
grep -q 'stub deploy failed' "$T/out" || host_fail "the run failed for another reason"
# shellcheck disable=SC2086
host_is host-a 101 0 $five $others
# shellcheck disable=SC2086
host_is host-b 102 3 ci-20000104-000000 ci-20000105-000000 $others

echo "6 deploy.yml, every host fine: all pruned, each after its deploy"
seed_hosts
run_deploy "" || host_fail "deploy.yml failed"
# shellcheck disable=SC2086
host_is host-a 101 3 ci-20000104-000000 ci-20000105-000000 $others
# shellcheck disable=SC2086
host_is host-b 102 3 ci-20000104-000000 ci-20000105-000000 $others

echo OK
