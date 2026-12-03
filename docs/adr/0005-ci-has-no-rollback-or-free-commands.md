# ADR 0005: CI has no rollback job and no job for free commands

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 |
| Guide | [Design decisions](../wiki/design-decisions.md), "Security" |

## Context

- CI holds an SSH key and the vault password for all hosts.
- An "adhoc" job ran any command on any host. A pipeline variable started it, and there was no diff to review.
- A rollback job in CI would let CI roll back any host.
- The Proxmox API token must not need root.

## Decision

1. There is no job that runs free commands on hosts. The "adhoc" job is removed.
2. Rollback is manual: a person restores the Proxmox snapshot.
3. The API token has a minimal role from `infra/scripts/proxmox-api-token.sh`.
4. Steps that only root can do are printed as commands for a person. Examples: `keyctl` and device passthrough with `pct set`.
5. CI variables are protected. Merge request pipelines from unprotected branches get no SSH key and no vault password.

## Rejected options

| Option | Reason |
|---|---|
| "adhoc" job | It had the same power as root on each host, without a review |
| Rollback button in CI | A compromised CI could roll hosts back |
| API token with root rights | One leaked token would control the whole cluster |

## Consequences

Advantages:

- Each change on a host comes from a reviewed diff.
- A contributor can open a merge request, but its pipeline deploys nothing.

Disadvantages:

- A rollback needs a person with access to Proxmox.
- Some first steps on a node need root by hand.
