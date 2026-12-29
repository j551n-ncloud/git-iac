# ADR 0010: A command that adopts running hosts and stacks

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-29 |
| Changes | [ADR 0002](0002-no-setup-wizard.md): one script that writes to the inventory is permitted |
| Related | [ADR 0009](0009-adopt-step-by-step.md): adopt the repo step by step |
| Guide | [Move a running homelab into this repo](../migration.md) |

## Context

- ADR 0009 decides that the repo takes over a lab that already runs. The user did each step by hand.
- For one stack, that is a compose file, an `env.j2`, one encrypted value for each secret and an entry in `host_vars`.
- An error in these steps is dangerous. A wrong project name starts the stack with empty volumes.
- ADR 0002 removed `bin/onboard`, because it worked one time only, could overwrite settings and knew the file layout.

## Decision

1. `infra/bin/adopt` takes over one running host or one running stack.
2. It only adds: a line, a file or an entry. It does not overwrite, restart or deploy.
3. The result is a diff in git. The user reviews it and commits it.
4. It reads the present state from Proxmox and Docker. It does not ask for values that it can read.
5. `ssh` and `sudo` ask for passwords themselves. The command does not receive or store them.
6. It stops if a deploy could lose data. If a check fails after the write, it removes its files again.
7. There is still no setup wizard. Network, keys and tokens stay a change by hand.

## Difference to `bin/onboard`

| | `bin/onboard` (removed) | `bin/adopt` |
|---|---|---|
| Use | One time, on a fresh clone | For each host and each stack |
| Existing settings | Could overwrite them | Adds only |
| Source of the values | Questions to the user | The running host |
| Test | By hand | Unit tests and an end-to-end test on each pull request |

## Rejected options

| Option | Reason |
|---|---|
| Documentation only | The steps are the same each time, and an error can hide the data of a stack |
| Import all stacks of a host in one run | One review for many services. ADR 0009 moves one stack at a time |
| Deploy directly after the adoption | The user must see the diff first, and the first deploy usually has a short downtime |

## Consequences

Advantages:

- To move a service takes minutes, and its secrets are encrypted from the first commit.
- The checks for project name, second compose file and leftover containers run each time.

Disadvantages:

- The command knows the form of a host line and of `stacks`. A change to these forms must also change the command.
- It cannot find each password in a compose file. The user must read the file.
- VMs need their own group, see the guide.
