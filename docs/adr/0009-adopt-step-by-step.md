# ADR 0009: Adopt the repo step by step, as a rolling migration

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Related | [ADR 0002](0002-no-setup-wizard.md) |
| Guide | [Design decisions](../wiki/design-decisions.md), "History" |

## Context

- The original lab did not start from this repo. It moved into it over about four months:
  - 2026-09: the deploy pipeline, then the build pipeline one week later.
  - 2026-10: k3s for CI runners and the internal reverse proxy.
  - 2026-11: infra as its own repo, with one shared inventory and the doctor.
  - 2026-12: file backups with restic.
- During the move, the lab ran all the time. Hosts and services that the repo did not manage yet ran next to the managed ones.
- A setup that builds everything at one time needs an empty Proxmox, or it replaces what already runs.

## Decision

1. The repo supports a rolling migration. A user moves one host or one stack at a time.
2. An existing guest goes into the inventory as one line. `provision.yml` compares it and never changes it.
3. A host lists only the stacks that the repo manages. Other containers on the host stay as they are.
   Each stack is its own compose project, so `remove_orphans` affects only that project.
4. Each part is optional and comes later when needed: runners, registry, k3s, VMs, Tang, backups.
5. A new homelab uses the same path. It starts with one host and adds the next ones.
6. A full move is never necessary. Hosts and stacks can stay outside the repo for as long as the user wants.

## Two rails, not a move now

In an existing homelab, the repo runs on a second rail next to the current setup.
The old rail keeps running. The user moves one host or one stack to the new rail when it is ready.

| | This repo | A platform that installs itself |
|---|---|---|
| Start | One host or one stack | The platform must own the setup from the start |
| Existing hosts | Run next to the managed ones | Move now, or the old and the new parts get in the way of each other |
| Speed of the move | The choice of the user | The pace of the platform |
| Stop after a step | The lab still works | A half move is hard to keep |

In short: you can move everything into the repo, but you do not need to.
See the [trade-offs](../wiki/design-decisions.md#trade-offs) for the projects that make more decisions for you.

## Rejected options

| Option | Reason |
|---|---|
| A setup that builds the whole lab in one run (#15, `bin/setup`) | It needs an empty Proxmox, and one failure stops all parts |
| A setup wizard (`bin/onboard`) | See [ADR 0002](0002-no-setup-wizard.md) |
| Rebuild all hosts from the repo on the first day | Downtime for all services, and no way back to the old state |

## Consequences

Advantages:

- The lab keeps running during the move.
- Each step is small, so a failure affects one host or one stack.
- A user can stop after any step and still has a working lab.

Disadvantages:

- During the move, some hosts and services are outside the repo. The repo does not show the full state of the lab.
- The user must keep track of what is already moved.
