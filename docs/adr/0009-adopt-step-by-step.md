# ADR 0009: Adopt the repo step by step, as a rolling migration

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Related | [ADR 0002](0002-no-setup-wizard.md), [ADR 0010](0010-adopt-command.md) |
| Guide | [Move a running homelab into this repo](../migration.md) |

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
7. The repo takes over an existing guest in place. It does not build a second system next to the lab.

## One rail that grows, not two rails

The repo grows into the existing lab. An existing guest becomes one inventory line, and the repo does not create it again.
There is one system, and it covers more of the lab with each step.

Platforms that install themselves put a second rail next to the existing lab.
To manage a service, you define it again in the model of the platform, and the platform creates a new guest for it.
Until everything is moved, the old lab and the platform run side by side as two systems.
With these platforms, you must move now, or you keep two systems.
With this repo, you can move everything, but you do not need to.

| | This repo | [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps) | [urbex](https://github.com/urbforge/urbex) |
|---|---|---|---|
| Start | One inventory line for a host that already runs | Bootstraps itself from a local Docker environment, then deploys its own `config` container to Proxmox | `urbex bootstrap` installs the platform services as LXCs: Forgejo, Komodo, Technitium, Keycloak, monitoring |
| An existing guest | Stays as it is. `provision.yml` compares it and never changes it | Its docs do not describe the adoption of a container that it did not create | Its docs do not describe adoption. A base service name that already exists stops the bootstrap |
| Unit of a service | The upstream compose file, as it is | A container definition in `libs/`: `container.env` and a Cinc (Chef) recipe | A service in `urbex.yaml`. The compose file is generated and overwritten |
| Other containers on a managed host | Stay as they are | Not described | One LXC for each service. A service removed from `urbex.yaml` loses its LXC on the next apply |
| Free addresses | The doctor checks them before a create (ping, ARP, inventory) | Not described | Its docs say that addresses are not checked |

Status of the comparison: the README and docs of both projects on 2026-12-03.
Both projects make more decisions for you, see the [trade-offs](../wiki/design-decisions.md#trade-offs).
If a project adds adoption of existing guests, update this table.

## Rejected options

| Option | Reason |
|---|---|
| A setup that builds the whole lab in one run (#15, `bin/setup`) | It needs an empty Proxmox, and one failure stops all parts |
| A platform next to the existing lab | Two systems until the move is complete, see the table above |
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
