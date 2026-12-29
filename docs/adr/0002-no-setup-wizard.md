# ADR 0002: No setup wizard, the inventory is the setup

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Replaces | `infra/bin/onboard` (beta, pull requests #12 and #18) |
| Related | [ADR 0009](0009-adopt-step-by-step.md): adopt the repo step by step |
| Changed by | [ADR 0010](0010-adopt-command.md): `bin/adopt` adds running hosts and stacks to the inventory |
| Guide | [Proxmox tutorial](../proxmox-tutorial.md), step 2 |

## Context

- `infra/bin/onboard` asked for values and wrote them into the sample files.
- The script was safe only on a fresh clone. On an existing setup, it could overwrite settings.
  It needed a guard and a `--force` flag for that reason.
- The script knew the layout of the inventory files. Each change to that layout broke it.
- A plan extended it to a wizard for choices, keys and GitLab tokens (#14).
  A second plan added `bin/setup` to build the hosts in order (#15). The estimate was about 3 days of work, mostly tests on real hardware.
- The tools in this repo apply the inventory again and again:
  - `bin/kickstart` runs the doctor, then creates, bootstraps and configures a host.
  - `provision.yml` creates the guests that are missing and compares the others.
  - A merge deploys the changed stacks.
- A wizard writes the files one time. After that, it has no function.

## Decision

1. The repo has no setup wizard and no onboarding script.
2. A user changes the inventory and the `group_vars` files by hand, in git.
3. The doctor gives the feedback: it checks the values before anything exists, on each run.
4. A new part, for example Harbor or zot, comes as a role with settings in the inventory. It does not come as a question in a wizard.

## Rejected options

| Option | Reason |
|---|---|
| `bin/onboard` (beta) | It works one time, on a fresh clone only, and it can overwrite settings |
| A wizard for choices, keys and tokens (#14) | It is a second way to the same files. It must change with each role |
| `bin/setup` to build all hosts in order (#15) | It repeats `kickstart`, `provision.yml` and the playbooks, and needs its own end-to-end tests |

## Consequences

Advantages:

- There is one way to change the setup: a diff in git, which a person can review.
- The same steps work for a new homelab and for a running homelab.
- No code depends on the layout of the inventory files.

Disadvantages:

- The first setup takes longer. The user must read the tutorial and change the files.
- The tutorial must stay correct and complete, because there is no script to help.
