# ADR 0004: A merge deploys only the changed stacks, after a snapshot

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 (decided 2026-09) |
| Guide | [Design decisions](../wiki/design-decisions.md), "Delivery" |

## Context

- One change must have one predictable effect.
- A deploy of all stacks for each merge restarts services that did not change.
- A bad deploy must be easy to undo.

## Decision

1. A push to `main` deploys only the stacks that the push changed. A changed stack entry in `host_vars` counts. Another changed host variable deploys all stacks of that host.
2. lint, compose-lint and preflight must pass first.
3. Changes to shared logic (`roles/`, `playbooks/`, `group_vars/`) do not deploy automatically. A person starts that deploy. Stacks that changed in the same push still deploy.
4. CI does not deploy the GitLab stack, because CI runs on it.
5. Each target gets a Proxmox snapshot before the deploy. After a successful deploy, the newest 3 stay. A failed deploy removes none.
6. `docker image prune -af` runs one time for each deployed host. The snapshot is the rollback, not the old images.

## Rejected options

| Option | Reason |
|---|---|
| Deploy all stacks on each merge | Restarts that nobody asked for, and a large effect for a small change |
| Deploy shared logic automatically | One change to a role affects all hosts at the same time |

## Consequences

Advantages:

- A README-only commit deploys nothing.
- The pipeline log shows which stacks changed.
- Each deploy is one snapshot rollback away.

Disadvantages:

- A change to a role needs a manual deploy.
- The storage must support snapshots: LVM-thin, ZFS or btrfs.
