#!/bin/bash
# End-to-end test of the rendered restic-backup script with a temporary
# local restic repository: backup, restore, a failed hook, retention and
# the read check. No S3 and no secrets. Runs as root in a throwaway
# container (the CI job), because the script uses fixed paths in /etc.
#
#   ansible-playbook -i ci-test, -c local tests/render_restic.yml
#   bash tests/restic_e2e.sh
set -euo pipefail

T=/tmp/restic-ci
RD=${RENDER_DIR:-$T/rendered}
D=$T/DATA
fail() { echo "FAIL: $*" >&2; exit 1; }
pass() { echo "ok: $*"; }
snapshots() { restic snapshots --host ci-test --json | python3 -c 'import json,sys; print(len(json.load(sys.stdin)))'; }
latest() { restic snapshots --host ci-test --latest 1 --json | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["id"])'; }
# The script prunes on Sundays by itself, so counts below do not assume a weekday.

[ "$(id -u)" = 0 ] || fail "run as root in a throwaway container"
command -v restic >/dev/null || fail "restic is not installed"

# --- the host layout that roles/restic_backup creates ----------------------
rm -rf "$T/DATA" "$T/stacks" "$T/repo" "$T/restore" /var/lib/restic-backup
mkdir -p "$D" "$T/stacks" /etc/restic /usr/local/sbin
install -m 0755 "$RD/restic-backup.sh" /usr/local/sbin/restic-backup
install -m 0755 "$RD/restic-sqlite-dump.py" /usr/local/sbin/restic-sqlite-dump
echo "ci-test-password" > /etc/restic/password
cat > /etc/restic/env <<ENV
RESTIC_REPOSITORY=$T/repo
RESTIC_PASSWORD_FILE=/etc/restic/password
RESTIC_CACHE_DIR=$T/cache
ENV
printf '%s\n' '# test excludes' '**/.cache' > /etc/restic/excludes
set -a; . /etc/restic/env; set +a

# --- data: files, a cache, a SQLite database, a stack with hook and excludes
mkdir -p "$D/app/files" "$D/app/.cache" "$D/app/live"
echo "hello" > "$D/app/files/a.txt"
head -c 200000 /dev/urandom > "$D/app/files/blob.bin"
echo "cache" > "$D/app/.cache/c"
echo "live db dir" > "$D/app/live/wal"
python3 - "$D/app/app.db" <<'PY'
import sqlite3, sys
c = sqlite3.connect(sys.argv[1]); c.execute("CREATE TABLE t (v)"); c.execute("INSERT INTO t VALUES ('row1')"); c.commit()
PY
mkdir -p "$T/stacks/app"
printf '#!/bin/bash\necho "dump of app" > %s/app/dump.sql\n' "$D" > "$T/stacks/app/backup-pre.sh"
echo "$D/app/live" > "$T/stacks/app/backup-exclude"

# --- 1. first run creates the repo and a snapshot --------------------------
/usr/local/sbin/restic-backup || fail "first backup exited $?"
python3 - <<'PY' || fail "status.json is wrong"
import json; s = json.load(open("/var/lib/restic-backup/status.json"))
assert s["rc"] == 0 and s["snapshot"]["id"], s
PY
[ "$(snapshots)" = 1 ] || fail "expected 1 snapshot"
first=$(latest)
pass "first backup: repo created, 1 snapshot, status rc 0"

# --- 2. restore and compare --------------------------------------------------
restic restore latest --target "$T/restore" >/dev/null
R=$T/restore$D
if ! cmp -s "$D/app/files/a.txt" "$R/app/files/a.txt" || ! cmp -s "$D/app/files/blob.bin" "$R/app/files/blob.bin"; then
  fail "restored files differ"
fi
[ "$(cat "$R/app/dump.sql")" = "dump of app" ] || fail "hook dump missing in the snapshot"
[ ! -e "$R/app/.cache" ] || fail "**/.cache was not excluded"
[ ! -e "$R/app/live" ] || fail "the stack's backup-exclude was not used"
python3 - "$R/.sqlite-dumps$D/app/app.db" <<'PY' || fail "SQLite copy missing or wrong in the snapshot"
import sqlite3, sys
assert [r[0] for r in sqlite3.connect(sys.argv[1]).execute("SELECT v FROM t")] == ["row1"]
PY
pass "restore: files equal, hook dump and SQLite copy present, excludes applied"

# --- 3. a failed hook is reported, the backup still runs --------------------
printf '#!/bin/bash\nexit 1\n' > "$T/stacks/app/backup-pre.sh"
set +e; /usr/local/sbin/restic-backup; rc=$?; set -e
[ "$rc" = 1 ] || fail "a failed hook should exit 1, got $rc"
[ "$(latest)" != "$first" ] || fail "the backup did not run after the failed hook"
python3 -c 'import json; assert json.load(open("/var/lib/restic-backup/status.json"))["rc"] == 1' || fail "status rc should be 1"
rm "$T/stacks/app/backup-pre.sh"
pass "failed hook: exit 1, snapshot still made, status rc 1"

# --- 4. retention: 20 old daily snapshots, then FORCE_PRUNE ------------------
# Kept with keep-daily 7, keep-weekly 4, keep-monthly 6 (ISO weeks): today,
# 2026-01-15 to 2026-01-20 (daily), 2026-01-11 (weekly), and 2026-01-01:
# with fewer months than keep-monthly, restic (0.17+) keeps the oldest
# snapshot as "oldest monthly snapshot". 9 in total.
for day in $(seq -w 1 20); do
  restic backup "$D" --host ci-test --tag scheduled --time "2026-01-$day 03:30:00" -q
done
old=$(restic snapshots --host ci-test --json | python3 -c 'import json,sys; print(sum(s["time"].startswith("2026-01") for s in json.load(sys.stdin)))')
[ "$old" = 20 ] || fail "expected 20 old snapshots before the prune, got $old"
# a run with a failed hook must not prune
printf '#!/bin/bash\nexit 1\n' > "$T/stacks/app/backup-pre.sh"
if FORCE_PRUNE=1 /usr/local/sbin/restic-backup >/dev/null; then fail "a failed hook should exit 1"; fi
rm "$T/stacks/app/backup-pre.sh"
old=$(restic snapshots --host ci-test --json | python3 -c 'import json,sys; print(sum(s["time"].startswith("2026-01") for s in json.load(sys.stdin)))')
[ "$old" = 20 ] || fail "a failed run pruned: $old of 20 old snapshots left"
pass "failed run: no prune"
FORCE_PRUNE=1 /usr/local/sbin/restic-backup >/dev/null || fail "backup with FORCE_PRUNE failed"
n=$(snapshots)
[ "$n" = 9 ] || fail "expected 9 snapshots after the prune, got $n"
restic snapshots --host ci-test --json | python3 -c '
import json, sys
days = sorted({s["time"][:10] for s in json.load(sys.stdin) if s["time"].startswith("2026-01")})
assert days == ["2026-01-01", "2026-01-11"] + [f"2026-01-{d}" for d in range(15, 21)], days'
pass "retention: pruned to the expected 9 snapshots"

# --- 5. the read check -------------------------------------------------------
FORCE_CHECK=1 /usr/local/sbin/restic-backup >/dev/null || fail "backup with FORCE_CHECK failed"
pass "check --read-data-subset passes"

echo "restic e2e: all passed"
