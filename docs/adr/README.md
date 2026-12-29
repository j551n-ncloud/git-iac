# Architecture decision records

An ADR (architecture decision record) states one decision and the reasons for it.
The [design decisions](../wiki/design-decisions.md) page gives the short overview.

| ADR | Decision |
|---|---|
| [0001](0001-restic-file-backups.md) | File backups with restic to S3 |
| [0002](0002-no-setup-wizard.md) | No setup wizard, the inventory is the setup |
| [0003](0003-compose-not-kubernetes.md) | Docker Compose on LXCs for applications, not Kubernetes |
| [0004](0004-merge-deploys-changed-stacks.md) | A merge deploys only the changed stacks, after a snapshot |
| [0005](0005-ci-has-no-rollback-or-free-commands.md) | CI has no rollback job and no job for free commands |
| [0006](0006-own-update-checker.md) | Pinned images and an own update checker, not Renovate |
| [0007](0007-submodule-sha-is-the-image-tag.md) | The submodule SHA is the image tag |
| [0008](0008-gitlab-is-the-source-of-truth.md) | GitLab is the source of truth, GitHub is a mirror |
| [0009](0009-adopt-step-by-step.md) | Adopt the repo step by step, as a rolling migration |
| [0010](0010-adopt-command.md) | A command that adopts running hosts and stacks |
