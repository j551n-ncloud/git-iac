#!/usr/bin/env bash
# Move to a new Tang, against stubs: bind, prove, remove, and every refusal.
# Needs ansible-playbook only. Run from the repo root: bash tests/luks_tang_e2e.sh
set -euo pipefail
cd "$(dirname "$0")/.."
export ANSIBLE_CONFIG="$PWD/ansible.cfg" ANSIBLE_ROLES_PATH="$PWD/roles"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
export STUB_STATE="$T" PATH="$PWD/tests/luks_stub:$PATH"
printf '0|pass|-\n1|tang|http://old.test:7500\n' > "$T/slots"
: > "$T/log"
run() { ansible-playbook -i localhost, tests/luks_tang.yml "$@" >"$T/out" 2>&1; }
ok() { run "$@" || { cat "$T/out"; echo "FAIL: expected success: $*"; exit 1; }; }
bad() { ! run "$@" || { cat "$T/out"; echo "FAIL: expected failure: $*"; exit 1; }; }
has() { grep -q "$1" "$T/slots" || { echo "FAIL: slots lack $1"; cat "$T/slots"; exit 1; }; }
hasnt() { ! grep -q "$1" "$T/slots" || { echo "FAIL: slots have $1"; cat "$T/slots"; exit 1; }; }

echo "1 thumbprint missing: nothing bound, even with remove"
ok; ok -e luks_tang_remove_old=true
hasnt new.test; has old.test

echo "2 thumbprint set: new bound next to old, old stays"
ok -e new_thp=newthp
has new.test; has old.test; has '^0|pass'

echo "3 second run binds nothing more"
ok -e new_thp=newthp; [ "$(grep -c '^bind' "$T/log")" = 1 ]

echo "4 verify passes"
ok -e new_thp=newthp -e luks_tang_verify=true

echo "5 new Tang down: verify and remove fail, old stays"
export STUB_DOWN=https://new.test
bad -e new_thp=newthp -e luks_tang_verify=true
bad -e new_thp=newthp -e luks_tang_remove_old=true
has old.test; has '^0|pass'
unset STUB_DOWN

echo "6 remove: old slot gone, passphrase and new stay"
ok -e new_thp=newthp -e luks_tang_remove_old=true
hasnt old.test; has new.test; has '^0|pass'
grep -q '^unbind 1' "$T/log"

echo "7 remove again changes nothing and the old URL is not rebound by remove"
ok -e new_thp=newthp -e luks_tang_remove_old=true
[ "$(grep -c '^unbind' "$T/log")" = 1 ]

echo "8 wrong passphrase: remove refuses before it unbinds"
printf '0|pass|-\n1|tang|http://old.test:7500\n2|tang|https://new.test\n' > "$T/slots"; : > "$T/log"
bad -e new_thp=newthp -e luks_tang_remove_old=true -e luks_passphrase=wrong-passphrase-xx
has old.test
if grep -q '^unbind' "$T/log"; then echo "FAIL: unbind ran"; exit 1; fi

echo "9 tang_new_url equals tang_url: refused"
bad -e new_thp=newthp -e luks_tang_verify=true -e '{"luks":{"name":"t","device":"/dev/stub","tang_url":"https://new.test","tang_new_url":"https://new.test","tang_new_thp":"x"}}'
echo "OK"
