#!/bin/bash
# Backup hook: run as root by the infra repo's restic-backup before it backs
# up /DATA (roles/docker_stack ships it next to the compose file).
#
# Dumps Postgres to /DATA/miniflux/dump/miniflux.sql. Name and user come from
# the container's own environment. Plain SQL on purpose: restic compresses it
# and deduplicates it better than a compressed dump. The file is replaced only
# after a complete dump. Restore: docs/wiki/backups.md.
set -euo pipefail
umask 077
cd "$(dirname "$0")"
out=/DATA/miniflux/dump
mkdir -p "$out"
docker compose -f docker-compose.yml exec -T db sh -c \
  'exec pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" --clean --if-exists' \
  > "$out/miniflux.sql.tmp"
mv -f "$out/miniflux.sql.tmp" "$out/miniflux.sql"
echo "miniflux: $(du -h "$out/miniflux.sql" | cut -f1) dumped"
