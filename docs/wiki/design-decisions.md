# Design decisions

This page gives the reasons for the design of git-iac.
Formal records are in [docs/adr](../adr/README.md).

## Core concepts

| Concept | Approach | Reasoning |
|:---|:---|:---|
| **One inventory** | `infra/inventory`: a host is one line (name, IP, node, vmid, sizes that differ). `deploy` reads it (`inventory = ../infra/inventory, inventory/`, cloned read-only in CI) | Hosts are defined once. infra decides which machines exist, deploy decides what runs on them |
| **A service is a compose file** | `deploy/compose/<name>/docker-compose.yml`, listed in the host's `host_vars` | Upstream compose files run as they are. Debugging is `docker compose logs` on the host, not a platform layer |
| **You choose where a stack runs** | Add it to an existing LXC, or create a new one from one inventory line | Small services share a host, critical or hardware-bound ones get their own, without one container per service by force |
| **Merge = deploy** | Push to `main` deploys only the stacks the push changed, after lint, compose-lint and preflight. A changed stack entry in `host_vars` counts. Another changed host variable deploys all stacks of that host. Stacks that changed in the same push as shared logic still deploy | One change, one predictable effect. A README-only commit deploys nothing |
| **Snapshot before every deploy** | Proxmox snapshot of the target, the newest 3 kept after a successful deploy | A bad deploy is one snapshot rollback away |
| **Rollback stays manual** | No rollback job in CI | A compromised CI should not be able to roll hosts back |
| **Pinned images, updates as MRs** | A daily job opens one MR per stack for a newer tag. Patch and minor auto-merge, majors wait | Fixes arrive by themselves, breaking changes need a person |
| **Root-only steps are printed, not automated** | Feature flags like `keyctl` and device passthrough are left to `pct set` as root | The API token never needs root |
| **Check before you create** | `bin/kickstart` runs a read-only doctor first: token rights, template, snapshot-capable storage, free IP, groups, node RAM | A 403 or a full disk shows up before anything exists, not halfway through |
| **Destructive steps need two keys** | The LUKS role formats only a completely blank disk and only with `luks_format: true`; `--skip-tags luks_format` never formats | A wrong device name cannot wipe data |

These decisions come from the operation of the original setup.

## Hosts and Proxmox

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
- **Staging is a normal host.** It is an LXC in the `[staging]` group. Give it stacks and deploy the branch manually with `--limit <staging host>`.
  The `deploy` job, `auto-deploy` and `fleet-report` skip the `[staging]` group.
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
  See the [backup guide](backups.md) and [ADR 0001](../adr/0001-restic-file-backups.md).

## Delivery

- **A merge deploys automatically, with guards.** lint, compose-lint and preflight must pass.
  A changed stack entry in `host_vars` counts. Another changed host variable deploys all stacks of that host.
  Shared logic (`roles/`, `playbooks/`, `group_vars/`) does not deploy automatically. Stacks that changed in the same push still deploy.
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

## Images, updates and CVEs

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

## Security

- **Minimal Proxmox token.** `infra/scripts/proxmox-api-token.sh` makes a role with only the necessary rights.
  It prints root-only steps as commands for a person.
- **Each secret value is encrypted with ansible-vault.** There is one `vault_<stack>.yml` per stack.
  CI variables are protected, so merge request pipelines from unprotected branches get no SSH key and no vault password.
  A contributor can open an MR, but its pipeline deploys nothing.
- **No job for free commands.** An "adhoc" job could run any command on any host for a short time. It was removed.
  It had the same power as root on each host. A pipeline variable started it, and there was no diff to review.
- **Host keys are not pinned.** LXCs get new addresses, and a committed `known_hosts` file became out of date each time.
  The cost is that a system that takes an IP address receives what a deploy copies to it.

## CI runners

- **One runner LXC by default, k3s optional.** One LXC with Docker and `gitlab-runner` is enough for most labs.
  For many builds, a 3-node k3s cluster runs builds and deploys in parallel on separate runners.
  Then a slow image build does not delay a deploy.
- **Do not put the runner on a host that the pipeline deploys to.**
- **GitLab CI, not GitHub Actions, for an internal registry.** Cloud runners cannot reach the registry.
  It is not worth the effort to make the registry public for one push.

## Network and edge (optional)

This part is optional. You choose how to publish services. The original setup uses these parts:

- **A VPS edge for public services.** The ISP gives DS-Lite, which has no own public IPv4 address.
  Public traffic goes through a reverse proxy on a VPS with WireGuard tunnels into the lab. CrowdSec is in front.
  The resources are YAML blueprints in their own repo. CI plans them on an MR and applies them on merge.
- **Split DNS at home.** A local AdGuard pair with a VIP resolves the public names to an internal reverse proxy.
  LAN clients thus stay in the local network.
- **Admin access through Tailscale** subnet routers instead of open ports.

## What was tried and dropped

- Kubernetes for every app (storage did not fit the hardware).
- Renovate (more moving parts than an own checker).
- A free-form "run a command on a host" CI job (too much blast radius).
- A rollback button in CI (see Core concepts).
- A setup wizard (`bin/onboard`), see [ADR 0002](../adr/0002-no-setup-wizard.md).

## Trade-offs

- **Not a one-click platform.** You choose and connect the reverse proxy, SSO and monitoring.
  [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps) and
  [urbex](https://github.com/urbforge/urbex) make more of these decisions for you.
- **GitLab CI only.** The pipelines are `.gitlab-ci.yml` files.
- **Deploys need GitLab.**
- **Stacks on a shared host share a snapshot.** A rollback of one LXC changes all its stacks. Give important services their own LXC.
- **Some steps are manual:** root-only Proxmox functions, rollback, and patching of the GitLab host.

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
