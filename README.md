# git-iac

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Proxmox VE 9](https://img.shields.io/badge/Proxmox%20VE-9-orange)](https://www.proxmox.com/)
[![Debian 13](https://img.shields.io/badge/Debian-13-A81D33)](https://www.debian.org/)
[![GitLab CI](https://img.shields.io/badge/CI-GitLab-FC6D26)](https://docs.gitlab.com/ee/ci/)

A homelab on Proxmox, run entirely from git with plain Ansible and Docker
Compose. One inventory line creates and patches a host, one compose file
is one service, and merging a change snapshots the target and deploys
only what changed.

This is a sanitized copy of a setup that runs a 3-node Proxmox cluster
with about 25 LXCs and a few VMs in production. It is published so the
approach and the reasoning behind it are readable. See
[What is verified](#what-is-verified) for what has run where.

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
- [Roadmap](#roadmap)
- [Sanitized fork](#sanitized-fork)
- [License](#license)

## Overview

Three repos in one GitLab group, kept together here so the handoffs are
readable in one place:

| | |
|---|---|
| [**infra/**](infra) | which hosts exist: Proxmox LXCs and cloud-init VMs from one inventory line, a read-only pre-flight before anything is created, bootstrapped, kept patched, encrypted data disks with Clevis/Tang, plus the CI runner (one LXC, or optionally a k3s cluster) and a minimal Proxmox API token script |
| [**deploy/**](deploy) | what runs on them: Ansible playbooks, run from GitLab CI, that snapshot the target and update Docker Compose stacks over SSH |
| [**build/**](build) | where your own images come from: builds them, pushes to a registry of your choice (GitLab's built-in one by default, zot or Harbor), checks them with Trivy, and opens a merge request against `deploy` to bump the pin |

`deploy` only ever consumes a pinned image reference, `build` is where one
comes from. Neither knows how the other works beyond the merge request
that passes between them. `infra` sits underneath both and owns the one
inventory everything reads.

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
| **Destructive steps need two keys** | The LUKS role formats only a completely blank disk and only with `luks_format: true`; `--skip-tags luks_format` never formats | A wrong device name can't wipe data |

## Design decisions

These come from running the original setup, newest lessons included.

### Hosts and Proxmox

- **Compose plus GitOps, not Kubernetes, for apps.** The original lab ran
  k3s on its three nodes for a few weeks with the goal of moving every
  service. It was dropped because shared storage (Ceph) did not fit the
  hardware: old CPUs, 1 GbE, too few disks. k3s stayed only for CI runners
  and an internal reverse proxy.
- **LXCs by default, VMs where needed.** Unprivileged Debian 13 LXCs with
  `nesting=1` run Docker fine. A VM is for raw disk passthrough or
  anything an LXC can't do.
- **Inventory as classes.** Defaults in `group_vars/all.yml`, per group in
  its group_vars, only deviations on the host line. A host that is off
  stays in its group, commented out with the reason and date, so Ansible
  never touches it and uncommenting brings it back.
- **Security updates automatic, everything else with a snapshot.**
  `unattended-upgrades` installs Debian security updates daily and never
  reboots. Docker is excluded, because a Docker upgrade restarts every
  container. `patch.yml` does full upgrades one host at a time, snapshot
  first, reboot only when needed. A weekly read-only report keeps one
  GitLab issue of pending updates that closes itself.
- **Patching the GitLab host stays local.** Patching it from CI would
  restart the GitLab that runs the job.
- **Staging is just a host.** A staging LXC is a host in the `[staging]`
  group: give it stacks like any host, deploy the branch to it by hand,
  merge when it looks right. Its secrets are its own (`group_vars/staging`),
  never production's. Delete the LXC when you're done.
- **VMs from a cloud image, set up through the API.** A per-node Debian 13
  genericcloud template (the image import is the one root step), then
  full clones with cloud-init through API parameters only (user, key, IP,
  DNS), no snippet files. Extra disks are addressed by
  `/dev/disk/by-id`, because `sdX` names swap between boots.
- **Encrypted data disks unlock through Tang.** LUKS2 with a Clevis
  binding and a passphrase slot as fallback. `_netdev` and `nofail` mean a
  missing Tang never blocks the boot; the volume stays locked and unlocks
  by itself when Tang returns.
- **Snapshot-capable storage is required.** LVM-thin, ZFS or btrfs.
  `patch.yml` fails closed without a snapshot. Hosts that can't be
  snapshotted (a VM with passthrough disks) are marked and rely on
  backups instead.

### Delivery

- **Auto-deploy on merge, with guards.** lint, compose-lint, unit tests and
  preflight must pass. Shared logic (`roles/`, `playbooks/`,
  `group_vars/`) never auto-deploys. The GitLab stack is forbidden in CI,
  because CI runs on it. Every target gets a snapshot first.
- **Preflight catches the silent mistakes.** `group_vars/` and `host_vars/`
  must live inside `inventory/` (outside, Ansible ignores them and still
  exits 0), and every host with stacks must be in `[managed]`.
- **A stack's directory name is its compose project name.** It prefixes
  volumes and networks, so renaming the directory orphans the data.
  Documented, and checked where possible.
- **Prune after each deploy.** `docker image prune -af` once per deployed
  host. The rollback is the snapshot, not old images.
- **GitLab is the source of truth, GitHub only a mirror.** One repo URL
  that matches the build submodule lets the pipeline bump versions. The
  accepted downside: deploys depend on GitLab being up.
- **One GitLab group.** Issues, merge requests and docs of all repos in
  one place (the image-update MRs, the CVE issues and the host-updates
  issue land on one board), group-level CI variables and runners, and
  roles inherited by every repo. Works on gitlab.com or self-hosted.

### Images, updates and CVEs

- **The unit of change is a pointer.** Image sources are git submodules in
  `build/`; moving a submodule SHA is what triggers a build. The image is
  tagged with that SHA, and a tag the registry already has is not rebuilt.
- **Registry layer cache, OS layer refreshed daily.** Builds use a
  registry-backed buildx cache (tag `buildcache` next to the image,
  `BUILD_CACHE=false` turns it off) and always `--pull` the base image.
  A cached `apt upgrade` / `apk upgrade` layer would otherwise never run
  again, so the build passes `APT_REFRESH` / `APK_REFRESH` set to today's
  date and the Dockerfiles use it right before the upgrade: that layer is
  rebuilt once a day and OS fixes land (found when Trivy kept reporting
  packages that were already fixed upstream). No persistent BuildKit
  daemon and no `if-not-present` pulls. A pull-through cache for docker.io
  and ghcr.io (Harbor or zot) speeds up base pulls and ends Docker Hub
  rate limits.
- **Own update checker, not Renovate.** One MR per stack, patch and minor
  auto-merge, majors held, `# image-check: ignore` per image. Renovate
  would have needed a self-run image and two tokens.
- **CVE scanning in two places.** Trivy after every push (report only, or a
  gate with `TRIVY_FAIL_ON`), and a daily scan of what `deploy` has pinned
  that keeps one issue per affected image and closes it when a clean image
  lands.

### Security

- **Minimal Proxmox token.** `infra/scripts/proxmox-api-token.sh` creates a
  role with only what the playbooks need. Anything root-only is printed as
  a command for a person to run.
- **Secrets are per-value ansible-vault**, one `vault_<stack>.yml` per
  stack. CI variables are protected, so merge request pipelines from
  unprotected branches get no SSH key and no vault password: a contributor
  can open an MR, but its pipeline deploys nothing.
- **No free-form shell job.** An "adhoc" job that ran any command on any
  host existed briefly and was removed: it was root-equivalent on every
  host, triggered by a pipeline variable, with no reviewable diff.
- **Host keys are not pinned.** LXCs get rebuilt and re-addressed, and a
  committed `known_hosts` went stale every time. The cost is documented:
  anything that takes over an IP receives what a deploy copies to it.

### CI runners

- **One runner LXC by default, k3s optional.** A single LXC with Docker and
  `gitlab-runner` is enough for most labs. With many builds and pipelines,
  a 3-node k3s cluster runs builds and deploys in parallel on separate
  runners, so a slow image build never holds up a deploy.
- **The runner never lives on a host the pipeline deploys to.**
- **GitLab CI, not GitHub Actions**, when the registry is internal-only:
  cloud runners can't reach it, and exposing it for one push isn't worth it.

### Network and edge (optional)

None of this is required; publishing and reverse proxy are your choice.
What the original setup uses and why:

- **A VPS edge for public services.** The ISP gives DS-Lite (no own public
  IPv4), so public traffic goes through a reverse proxy on a VPS with
  WireGuard tunnels into the lab, with CrowdSec in front. Its resources are
  YAML blueprints in their own repo, planned on MR and applied on merge.
- **Split DNS at home.** A local AdGuard pair with a VIP resolves the
  public names to an internal reverse proxy, so LAN clients never leave
  the house.
- **Admin access over Tailscale** subnet routers instead of open ports.

### What was tried and dropped

- Kubernetes for every app (storage didn't fit the hardware).
- Renovate (more moving parts than an own checker).
- A free-form "run a command on a host" CI job (too much blast radius).
- A rollback button in CI (see Core concepts).

## History

- **Early 2026:** the public edge first (a VPS reverse proxy with WireGuard
  tunnels into the lab, resources as YAML blueprints).
- **Spring 2026:** tried [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps)
  and contributed multi-node cluster support upstream: a fix so
  `PROXMOX_NODE` is honored in every role task instead of a hardcoded node
  ([#303](https://github.com/stevius10/Proxmox-GitOps/pull/303), merged as
  [#308](https://github.com/stevius10/Proxmox-GitOps/pull/308)). A
  self-bootstrapping platform turned out to be more than this lab wanted.
- **2026-09:** the deploy pipeline, in the style of the Ansible setup used
  at work to manage 200+ HPC nodes: plain inventories, roles, one change
  one effect. Since then about 690 commits and 260 merged MRs in deploy
  alone, plus the build pipeline a week later.
- **2026-10:** k3s for CI runners and the internal reverse proxy, after
  Kubernetes for all apps was dropped.
- **2026-11:** infra as its own repo with one shared inventory, the doctor,
  cloud-init VMs and Clevis/Tang data disks.

## Trade-offs

- **Not a one-click platform.** You choose and wire the reverse proxy,
  SSO and monitoring yourself. Projects like
  [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps) or
  [urbex](https://github.com/urbforge/urbex) make more of those decisions
  for you.
- **GitLab CI only.** The pipelines are `.gitlab-ci.yml`.
- **Deploys depend on GitLab** being up.
- **Shared hosts share a snapshot.** Rolling back one LXC rolls back every
  stack on it. Give critical services their own LXC.
- **Manual steps by design:** root-only Proxmox features, rollback,
  patching the GitLab host.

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

- Proxmox VE 8 or 9 with snapshot-capable storage, and a Debian 13 LXC template
- A static address range your DHCP server doesn't hand out
- GitLab (gitlab.com or self-hosted) and one runner on your LAN
- A workstation with Python 3, `ansible-core`, `git` and `ssh`

### Quick start

The full walkthrough is [docs/proxmox-tutorial.md](docs/proxmox-tutorial.md).
In short:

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

## Roadmap

- **Staging kept out of production runs** (`managed:!staging` in the
  deploy jobs), running in the private original.
- **The doctor for VMs.** It checks LXCs only so far.

## Sanitized fork

- Hostnames, domains, registry URLs, group and account names are
  `example.com` / `example-org` placeholders.
- IP addresses are documentation addresses; `infra/`'s example inventory
  uses `192.168.1.x` and `pve1`/`app1`/`runner1`. Replace them with yours.
- No secret is included. Every vault file ships as `.example` with
  `CHANGE-ME` values, and every credential the pipelines use is a CI/CD
  variable, documented in each repo's `.gitlab-ci.yml` header.
- `build/`'s image sources are two sample projects, and `deploy/`'s stacks
  are a representative handful (`ghost`, `homepage`, `vaultwarden`,
  `auth`, `gitlab`, `dashboard`).

Each repo's README has a "What to change if you fork this" section.

## License

MIT, see [LICENSE](LICENSE).
