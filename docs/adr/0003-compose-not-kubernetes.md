# ADR 0003: Docker Compose on LXCs for applications, not Kubernetes

| | |
|---|---|
| Status | Accepted |
| Date | 2026-12-03 (decided 2026-10) |
| Guide | [Design decisions](../wiki/design-decisions.md), "Hosts and Proxmox" |

## Context

- The original lab ran k3s on three nodes for a few weeks. The goal was to move all services to it.
- Stateful applications in Kubernetes need shared storage, for example Ceph.
- The hardware did not fit Ceph: old CPUs, 1 GbE and few disks.
- Most upstream projects ship a `docker-compose.yml` file.

## Decision

1. Each application is a compose file in `deploy/compose/<name>/docker-compose.yml`.
2. A host lists its stacks in its `host_vars`.
3. The hosts are unprivileged Debian 13 LXCs with `nesting=1`, so that Docker can run.
4. A host is a VM only for raw disk passthrough or for functions that an LXC does not have.
5. k3s stays only for CI runners and an internal reverse proxy.

## Rejected options

| Option | Reason |
|---|---|
| k3s for all applications | Shared storage did not fit the hardware |
| One LXC for each service, always | Small services can share a host. The user chooses |
| VMs as the default | They use more RAM and disk than LXCs |

## Consequences

Advantages:

- Upstream compose files run without changes.
- Debugging is `docker compose logs` on the host, without a platform layer.
- A Proxmox snapshot of the LXC is the rollback.

Disadvantages:

- Stacks on a shared host share a snapshot. A rollback changes all of them.
- No automatic failover to another node.
