# git-iac

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Proxmox VE 9](https://img.shields.io/badge/Proxmox%20VE-9-orange)](https://www.proxmox.com/)
[![Debian 13](https://img.shields.io/badge/Debian-13-A81D33)](https://www.debian.org/)
[![GitLab CI](https://img.shields.io/badge/CI-GitLab-FC6D26)](https://docs.gitlab.com/ee/ci/)

This repo runs a homelab on Proxmox from git, with Ansible and Docker Compose.

- One inventory line creates and patches a host.
- One compose file is one service.
- A merge takes a snapshot of the target and deploys only the changed stacks.

This is a sanitized copy of a production setup with 3 Proxmox nodes, about 25 LXCs and a few VMs.
The copy shows the method and the reasons. See [What is verified](#what-is-verified) for the tested parts.

## Table of contents

- [Overview](#overview)
- [Architecture](#architecture)
- [Core concepts](#core-concepts)
- [Design decisions](#design-decisions)
  - [Hosts and Proxmox](#hosts-and-proxmox)
  - [Delivery](#delivery)
  - [Images, updates and CVEs](#images-updates-and-cves)
  - [Security](#security)
  - [CI runners](#ci-runners)
  - [Network and edge (optional)](#network-and-edge-optional)
  - [What was tried and dropped](#what-was-tried-and-dropped)
- [History](#history)
- [Trade-offs](#trade-offs)
- [What is verified](#what-is-verified)
- [Usage](#usage)
- [Extending it](#extending-it)
- [Registry and CVE scanning](#registry-and-cve-scanning)
- [Guides and decision records](#guides-and-decision-records)
- [Roadmap](#roadmap)
- [Sanitized fork](#sanitized-fork)
- [License](#license)

## Overview

The setup has three repos in one GitLab group. They are together here, so you can read all parts in one place:

| | |
|---|---|
| [**infra/**](infra) | which hosts exist: Proxmox LXCs and cloud-init VMs from one inventory line, a read-only pre-flight before anything is created, bootstrapped, kept patched, encrypted data disks with Clevis/Tang, plus the CI runner (one LXC, or optionally a k3s cluster) and a minimal Proxmox API token script |
| [**deploy/**](deploy) | what runs on them: Ansible playbooks, run from GitLab CI, that snapshot the target and update Docker Compose stacks over SSH |
| [**build/**](build) | where your own images come from: builds them, pushes to a registry of your choice (GitLab's built-in one by default, zot or Harbor), checks them with Trivy, and opens a merge request against `deploy` to bump the pin |

`build` makes an image. `deploy` uses a pinned image reference. A merge request is the only link between them.
`infra` is the base for both and owns the shared inventory.

## Architecture

```mermaid
flowchart LR
  subgraph infra["infra/"]
    inv["inventory<br/>one line per host"]
    ks["bin/kickstart<br/>doctor, create LXC or VM,<br/>bootstrap, base"]
    enc["tang.yml + luks.yml<br/>encrypted data disks"]
    life["patch.yml, dist_upgrade.yml<br/>snapshot first"]
  end
  src["project source"] -->|commit| b["build/<br/>build, Trivy, push"]
  b -->|image:&lt;source SHA&gt;| reg["registry<br/>GitLab, zot or Harbor"]
  b -->|MR bumping the pin| d["deploy/<br/>compose stacks"]
  upd["daily image check"] -->|MR per stack| d
  d -->|merge: snapshot,<br/>compose up| host["LXC or VM"]
  inv -.->|read by| d
  ks --> host
  life --> host
  enc --> host
  reg -.->|pulled at deploy| host
```

## Core concepts

| Concept | Approach | Reasoning |
|:---|:---|:---|
| **One inventory** | `infra/inventory`: a host is one line (name, IP, node, vmid, sizes that differ). `deploy` reads it (`inventory = ../infra/inventory, inventory/`, cloned read-only in CI) | Hosts are defined once. infra decides which machines exist, deploy decides what runs on them |
| **A service is a compose file** | `deploy/compose/<name>/docker-compose.yml`, listed in the host's `host_vars` | Upstream compose files run as they are. Debugging is `docker compose logs` on the host, not a platform layer |
| **You choose where a stack runs** | Add it to an existing LXC, or create a new one from one inventory line | Small services share a host, critical or hardware-bound ones get their own, without one container per service by force |
| **Merge = deploy** | Push to `main` deploys only the stacks the push changed, after lint, compose-lint, unit tests and preflight | One change, one predictable effect. A README-only commit deploys nothing |
| **Snapshot before every deploy** | Proxmox snapshot of the target, the last 3 kept | A bad deploy is one snapshot rollback away |
| **Rollback stays manual** | No rollback job in CI | A compromised CI should not be able to roll hosts back |
| **Pinned images, updates as MRs** | A daily job opens one MR per stack for a newer tag. Patch and minor auto-merge, majors wait | Fixes arrive by themselves, breaking changes need a person |
| **Root-only steps are printed, not automated** | Feature flags like `keyctl` and device passthrough are left to `pct set` as root | The API token never needs root |
| **Check before you create** | `bin/kickstart` runs a read-only doctor first: token rights, template, snapshot-capable storage, free IP, groups, node RAM | A 403 or a full disk shows up before anything exists, not halfway through |
| **Destructive steps need two keys** | The LUKS role formats only a completely blank disk and only with `luks_format: true`; `--skip-tags luks_format` never formats | A wrong device name cannot wipe data |

## Design decisions

These decisions come from the operation of the original setup.

### Hosts and Proxmox

- **Compose and GitOps, not Kubernetes, for apps.** The original lab used k3s on three nodes for a few weeks.
  The goal was to move all services. Shared storage (Ceph) did not fit the hardware: old CPUs, 1 GbE and few disks.
  k3s stays only for CI runners and an internal reverse proxy.
- **LXCs by default, VMs when necessary.** Unprivileged Debian 13 LXCs with `nesting=1` can run Docker.
  Use a VM for raw disk passthrough or for functions that an LXC does not have.
- **Inventory as classes.** Defaults are in `group_vars/all.yml`, and group settings are in the group_vars of the group.
  The host line has only the differences. A host that is off stays in its group, commented out with the reason and date.
- **Security updates are automatic. Other updates need a snapshot.** `unattended-upgrades` installs Debian security updates each day and does not reboot.
  It excludes Docker, because a Docker upgrade restarts all containers.
  `patch.yml` does full upgrades for one host at a time. It takes a snapshot first and reboots only when necessary.
  A weekly report keeps one GitLab issue with the pending updates. The issue closes automatically.
- **Patch the GitLab host locally.** A patch from CI restarts the GitLab that runs the job.
- **Staging is a normal host.** It is an LXC in the `[staging]` group. Give it stacks and deploy the branch manually.
  Merge when the result is correct. Staging has its own secrets (`group_vars/staging`) and does not use production secrets.
  Delete the LXC when you do not need it.
- **VMs come from a cloud image through the API.** Each node has a Debian 13 genericcloud template. The image import is the only root step.
  Full clones get user, key, IP address and DNS through cloud-init API parameters, without snippet files.
  Extra disks use `/dev/disk/by-id`, because `sdX` names can change between boots.
- **Encrypted data disks unlock through Tang.** LUKS2 has a Clevis binding and a passphrase slot as the fallback.
  With `_netdev` and `nofail`, a missing Tang server does not block the boot. The volume unlocks when Tang returns.
- **The storage must support snapshots.** Use LVM-thin, ZFS or btrfs. `patch.yml` stops if it cannot take a snapshot.
  A VM with passthrough disks cannot have snapshots. Mark such a host, and use backups instead.
- **Each host backs up its own data.** restic sends `/DATA` to S3 storage each night.
  See the [backup guide](docs/wiki/backups.md) and [ADR 0001](docs/adr/0001-restic-file-backups.md).

### Delivery

- **A merge deploys automatically, with guards.** lint, compose-lint, unit tests and preflight must pass.
  Shared logic (`roles/`, `playbooks/`, `group_vars/`) does not deploy automatically.
  CI must not deploy the GitLab stack, because CI runs on it. Each target gets a snapshot first.
- **Preflight finds silent errors.** `group_vars/` and `host_vars/` must be in `inventory/`.
  In other places, Ansible ignores them and still exits with 0. Each host with stacks must be in `[managed]`.
- **The directory name of a stack is its compose project name.** It is the prefix of volumes and networks.
  A new directory name orphans the data. Preflight checks this where possible.
- **Prune after each deploy.** `docker image prune -af` runs one time per deployed host. The snapshot is the rollback, not old images.
- **GitLab is the source of truth. GitHub is only a mirror.** One repo URL that matches the build submodule lets the pipeline change versions.
  The disadvantage is that deploys need GitLab.
- **One GitLab group.** Issues, merge requests and docs of all repos are in one place.
  The image-update MRs, the CVE issues and the host-updates issue are on one board.
  All repos inherit CI variables, runners and roles. This works on gitlab.com and on a self-hosted GitLab.

### Images, updates and CVEs

- **The unit of change is a pointer.** Image sources are git submodules in `build/`. A new submodule SHA starts a build.
  The SHA is the image tag. The pipeline does not rebuild a tag that the registry already has.
- **The layer cache is in the registry, and the OS layer is new each day.** Builds use a buildx cache in the registry.
  The cache tag is `buildcache`, next to the image. `BUILD_CACHE=false` turns it off. Builds always `--pull` the base image.
- **Why the OS layer is new each day.** A cached `apt upgrade` or `apk upgrade` layer does not run again.
  The build sets `APT_REFRESH` and `APK_REFRESH` to the current date, and the Dockerfiles use them before the upgrade.
  Before this change, Trivy reported packages that already had a fix upstream.
- **No persistent BuildKit daemon and no `if-not-present` pulls.** A pull-through cache (Harbor or zot) for docker.io and ghcr.io makes base pulls faster.
  It also prevents Docker Hub rate limits.
- **An own update checker, not Renovate.** It opens one MR per stack. Patch and minor updates merge automatically, and major updates wait.
  `# image-check: ignore` excludes an image. Renovate needed a self-run image and two tokens.
- **CVE scans in two places.** Trivy runs after each push. It only reports, or it is a gate with `TRIVY_FAIL_ON`.
  A daily scan checks the images that `deploy` has pinned. It keeps one issue per affected image and closes it for a clean image.

### Security

- **Minimal Proxmox token.** `infra/scripts/proxmox-api-token.sh` makes a role with only the necessary rights.
  It prints root-only steps as commands for a person.
- **Each secret value is encrypted with ansible-vault.** There is one `vault_<stack>.yml` per stack.
  CI variables are protected, so merge request pipelines from unprotected branches get no SSH key and no vault password.
  A contributor can open an MR, but its pipeline deploys nothing.
- **No job for free commands.** An "adhoc" job could run any command on any host for a short time. It was removed.
  It had the same power as root on each host. A pipeline variable started it, and there was no diff to review.
- **Host keys are not pinned.** LXCs get new addresses, and a committed `known_hosts` file became out of date each time.
  The cost is that a system that takes an IP address receives what a deploy copies to it.

### CI runners

- **One runner LXC by default, k3s optional.** One LXC with Docker and `gitlab-runner` is enough for most labs.
  For many builds, a 3-node k3s cluster runs builds and deploys in parallel on separate runners.
  Then a slow image build does not delay a deploy.
- **Do not put the runner on a host that the pipeline deploys to.**
- **GitLab CI, not GitHub Actions, for an internal registry.** Cloud runners cannot reach the registry.
  It is not worth the effort to make the registry public for one push.

### Network and edge (optional)

This part is optional. You choose how to publish services. The original setup uses these parts:

- **A VPS edge for public services.** The ISP gives DS-Lite, which has no own public IPv4 address.
  Public traffic goes through a reverse proxy on a VPS with WireGuard tunnels into the lab. CrowdSec is in front.
  The resources are YAML blueprints in their own repo. CI plans them on an MR and applies them on merge.
- **Split DNS at home.** A local AdGuard pair with a VIP resolves the public names to an internal reverse proxy.
  LAN clients thus stay in the local network.
- **Admin access through Tailscale** subnet routers instead of open ports.

### What was tried and dropped

- Kubernetes for every app (storage did not fit the hardware).
- Renovate (more moving parts than an own checker).
- A free-form "run a command on a host" CI job (too much blast radius).
- A rollback button in CI (see Core concepts).

## History

- **Early 2026:** The public edge came first: a VPS reverse proxy with WireGuard tunnels and YAML blueprints.
- **Spring 2026:** A test of [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps) included an upstream contribution for multi-node clusters.
  The fix makes each role task use `PROXMOX_NODE` instead of a fixed node
  ([#303](https://github.com/stevius10/Proxmox-GitOps/pull/303), merged as
  [#308](https://github.com/stevius10/Proxmox-GitOps/pull/308)).
  A platform that installs itself was more than this lab needed.
- **2026-09:** The deploy pipeline uses the style of an Ansible setup at work for more than 200 HPC nodes: plain inventories, roles, and one effect per change.
  Since then, deploy has about 690 commits and 260 merged MRs. The build pipeline came one week later.
- **2026-10:** k3s for CI runners and the internal reverse proxy, after the end of Kubernetes for all apps.
- **2026-11:** infra became its own repo with one shared inventory, the doctor, cloud-init VMs and Clevis/Tang data disks.
- **2026-12:** File backups with restic.

## Trade-offs

- **Not a one-click platform.** You choose and connect the reverse proxy, SSO and monitoring.
  [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps) and
  [urbex](https://github.com/urbforge/urbex) make more of these decisions for you.
- **GitLab CI only.** The pipelines are `.gitlab-ci.yml` files.
- **Deploys need GitLab.**
- **Stacks on a shared host share a snapshot.** A rollback of one LXC changes all its stacks. Give important services their own LXC.
- **Some steps are manual:** root-only Proxmox functions, rollback, and patching of the GitLab host.

## What is verified

| Where | What |
|---|---|
| **In production, in the private original** | creating LXCs with `bin/kickstart`, bootstrap, base and unattended upgrades, `patch.yml`, deploy with snapshot and auto-deploy, the image update MRs, build with Harbor and its CVE scan, k3s runners |
| **Run on a real Proxmox in the private original, then ported** | the doctor, cloud-init VMs, Tang, LUKS with Clevis including reboot, Tang down, recovery and the refusal to format a non-blank disk (2026-11-30, see [infra/README.md](infra/README.md#what-is-verified)) |
| **Run nightly in the private original since 2026-12-01, then ported** | restic backup of `/DATA` to S3 on 7 hosts, one restore test; the weekly prune has not run yet |
| **Run here** | `ansible-inventory --graph`, `--syntax-check` on every playbook, `bash -n` on every script, Jinja rendering of the k3s templates, the unit tests in `build/` and `deploy/`, `proxmox-api-token.sh` against a stand-in for `pveum` |
| **Tested** | the `gitlab_runner` role, the first-node handling in `k3s`, the `zot` role, the k3s registry mirror options, the Trivy jobs |

Details per repo: [infra/README.md](infra/README.md#what-is-verified),
[build/README.md](build/README.md#cve-scanning).

## Usage

### Requirements

- Proxmox VE 8 or 9 with storage that supports snapshots, and a Debian 13 LXC template
- A static address range that the DHCP server does not use
- GitLab (gitlab.com or self-hosted) and one runner on your LAN
- A workstation with Python 3, `ansible-core`, `git` and `ssh`

### Quick start

For the full procedure, see [docs/proxmox-tutorial.md](docs/proxmox-tutorial.md). This is the short version:

```bash
# 1. a minimal API token (run on a Proxmox node, as root)
ssh root@<node> 'bash -s' < infra/scripts/proxmox-api-token.sh > infra/.proxmox.json

# 2. your network, storage and nodes
$EDITOR infra/inventory/group_vars/all.yml infra/inventory/05-proxmox

# 3. a host is one line; kickstart suggests a free vmid, IP and node
infra/bin/kickstart --free
infra/bin/kickstart <host> --check     # dry run, then without --check

# 4. the runner, then stacks
ansible-playbook infra/playbooks/runner.yml --limit <runner>
ansible-playbook deploy/playbooks/deploy.yml --limit <host> -e stack_filter=<name>
```

### Files and configuration

| Path | What |
|---|---|
| `infra/inventory/` | hosts, one line each, in numbered files; group classes in `group_vars/` |
| `infra/bin/kickstart` | create, bootstrap and base a host from its inventory line |
| `infra/playbooks/` | doctor, provision, bootstrap, base, runner, registry, k3s, tang, luks, backup, patch, dist_upgrade, reports |
| `infra/roles/` | `base`, `docker`, `tailscale`, `host_bootstrap`, `proxmox_lxc`, `proxmox_vm`, `proxmox_snapshot`, `proxmox_host`, `gitlab_runner`, `zot`, `k3s`, `tang`, `luks_clevis`, `restic_backup` |
| `deploy/compose/` | one directory per stack |
| `deploy/inventory/host_vars/` | which stacks run on which host |
| `deploy/inventory/group_vars/<env>/vault_<stack>.yml` | per-stack secrets (`.example` files here) |
| `build/projects/` | image sources as submodules |
| `docs/proxmox-tutorial.md` | the walkthrough |

### Lifecycle

| When | What |
|---|---|
| on merge | auto-deploy of the changed stacks, snapshot first |
| daily | image update MRs (patch/minor auto-merge), CVE scan of the pinned images |
| each night | restic backup of `/DATA` |
| weekly | pending host updates in one issue |
| by hand | `patch.yml`, `dist_upgrade.yml`, rollback, root-only Proxmox steps |

## Extending it

**A new service** on an existing host:

```yaml
# deploy/inventory/host_vars/<host>.yml
stacks:
  - name: myapp
    compose_src: compose/myapp     # deploy/compose/myapp/docker-compose.yml
    env_vault: true                # renders env.j2 from vault_myapp.yml
```

**A new host**: one line in `infra/inventory/0x-*`, then
`infra/bin/kickstart <host>`.

**Your own image**: add its repo as a submodule under `build/projects/`
with a `Dockerfile`. The next push builds it and opens the deploy MR.

## Registry and CVE scanning

| Setting | Variable | Old (still works) |
|---|---|---|
| registry host | `REGISTRY_URL` | `HARBOR_URL` |
| namespace | `REGISTRY_PROJECT` | `HARBOR_PROJECT` |
| login | `REGISTRY_USER` | `HARBOR_ROBOT_USER` |
| password | `REGISTRY_PASSWORD` | `HARBOR_ROBOT_TOKEN` |

With none set, CI uses GitLab's own container registry.

| Variable | Default | What |
|---|---|---|
| `CVE_BACKEND` | `trivy` | daily scan: `trivy` scans the pinned images from the registry, `harbor` reads Harbor's results |
| `TRIVY_SEVERITY` | `HIGH,CRITICAL` | severities reported |
| `TRIVY_FAIL_ON` | unset | makes the build-time check a gate, e.g. `CRITICAL` |
| `CVE_ISSUE_ON` | `fixable` | what opens an issue: `fixable` or `critical` |

## Guides and decision records

| Page | Content |
|---|---|
| [Proxmox tutorial](docs/proxmox-tutorial.md) | The full setup procedure |
| [File backups with restic](docs/wiki/backups.md) | Install, check and restore backups |
| [ADR 0001](docs/adr/0001-restic-file-backups.md) | Why the backups use restic and S3 |

## Roadmap

- **Keep staging out of production runs** (`managed:!staging` in the deploy jobs). This runs in the private original.
- **The doctor for VMs.** The doctor checks only LXCs.

## Sanitized fork

- Hostnames, domains, registry URLs, group names and account names are placeholders (`example.com`, `example-org`).
- IP addresses are documentation addresses. The inventory of `infra/` uses `192.168.1.x` and names such as `pve1`, `app1` and `runner1`.
- Replace these addresses and names with your values.
- The repo contains no secrets. Vault files are `.example` files with `CHANGE-ME` or `REPLACE_ME` values.
- Credentials of the pipelines are CI/CD variables. The header of each `.gitlab-ci.yml` explains them.
- `build/` has two sample projects. `deploy/` has a small selection of stacks
  (`ghost`, `homepage`, `vaultwarden`, `auth`, `gitlab`, `dashboard`, and the unassigned database example `miniflux`).

The READMEs of `deploy` and `build` have a section "What to change if you fork this".

## License

MIT, see [LICENSE](LICENSE).
