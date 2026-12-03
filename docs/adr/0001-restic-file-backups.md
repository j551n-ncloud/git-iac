# ADR 0001: File backups with restic to S3

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-01 |
| Guide | [File backups with restic](../wiki/backups.md) |

An ADR (architecture decision record) states one decision and the reasons for it.

## Context

- Whole-guest backups existed, but only inside the lab.
- The file data had no copy outside the lab.
- The setup must be in git, so that a review shows each change.
- A failure of the CI system must not stop the backups.

## Decision

1. Each host backs up its own data with restic.
2. Each host has its own encrypted S3 repository.
3. `/opt/stacks/<stack>` holds only files from git and the rendered `.env` file.
4. `/DATA/<stack>` holds the application data.
5. The infra repo installs the backup. The deploy repo ships the hooks for each stack.
6. A systemd timer on each host starts the backup.
7. A failed backup opens a GitLab issue.

## Rejected options

| Option | Reason |
|---|---|
| Zerobyte | Its settings are in its own database and not in git |
| rsync or rclone | They make a mirror without a history of versions. rsync cannot use S3 |
| S3 datastore of Proxmox Backup Server | It was a technology preview |
| Backups from CI | GitLab would back itself up. CI would need a root key, and a job timeout could stop the backup |

## Consequences

Advantages:

- One path per host covers all application data.
- Old snapshots stay available after a deletion or a bad change.
- The backups do not depend on GitLab or CI.

Disadvantages:

- Data outside `/DATA` is not in the backup.
- Without the repository password, nobody can read the backups.
- No report arrives if a host is down or a timer does not start.
- Each host must have S3 keys. A person with root access to the host can read them.
