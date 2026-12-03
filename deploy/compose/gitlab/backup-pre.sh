#!/bin/bash
# Backup hook: run as root by the infra repo's restic-backup before it
# backs up /DATA (roles/docker_stack ships it to /opt/stacks/gitlab).
#
# A consistent GitLab backup (DB dump, repositories, uploads, packages) as
# /DATA/gitlab/data/backups/restic_gitlab_backup.tar, overwritten every
# night: restic keeps the history, and an uncompressed tar with a fixed
# name dedups well. CI job logs and artifacts are skipped (rebuilt by CI).
# backup-exclude leaves out the live copies the archive already holds.
#
# Restore: /DATA/gitlab/config (gitlab.rb, gitlab-secrets.json: NOT in the
# archive) first, then `gitlab-backup restore BACKUP=restic` in the container.
set -euo pipefail
docker exec gitlab gitlab-backup create BACKUP=restic STRATEGY=copy COMPRESS_CMD=cat \
  SKIP=builds,artifacts GITLAB_BACKUP_MAX_CONCURRENCY=2 >/tmp/gitlab-backup.log 2>&1 \
  || { tail -20 /tmp/gitlab-backup.log; exit 1; }
tail -2 /tmp/gitlab-backup.log
ls -l /DATA/gitlab/data/backups/restic_gitlab_backup.tar
