# infra

The hosts themselves: which Proxmox guests exist, how they are prepared,
which packages they carry and how they get updated. What runs on them
(docker stacks) lives in [`deploy/`](../deploy), which can read this
repo's inventory.

| | |
|---|---|
| **infra** (this) | hosts: create the LXC, bootstrap, base packages and security updates, Debian upgrades, the CI runner, an optional zot registry, optional k3s nodes |
| [**deploy**](../deploy) | stacks: compose projects on those hosts |

Step by step on your own Proxmox: [docs/proxmox-tutorial.md](../docs/proxmox-tutorial.md).

> **Sample inventory.** Every address (`192.168.1.x`), node (`pve1` to
> `pve3`) and host name (`app1`, `runner1`, `k3s1`) here is an example.
> Nothing in this directory has been run against a real Proxmox by the
> person who published it; see "What is verified" below.

```mermaid
flowchart TD
  line["one line in inventory/0x-*<br/>name, IP, node, vmid, size overrides"]
  subgraph ks ["bin/kickstart HOST"]
    doc["doctor.yml<br/>read-only pre-flight, stops on FAIL<br/>(LXCs; VMs are skipped)"]
    prov["provision.yml<br/>one play per guest type"]
    lxc["proxmox_lxc<br/>LXC via API, nesting only<br/>(+ raw lxc.* lines for k3s)"]
    vm["proxmox_vm<br/>clone of the node's cloud template,<br/>cloud-init via API, extra disks"]
    boot["bootstrap.yml<br/>deploy user, key, sudo, /opt/stacks"]
    base["base.yml<br/>packages, security updates,<br/>docker on docker_hosts, tailscale"]
    doc --> prov
    prov -->|"LXCs"| lxc
    prov -->|"[vms]"| vm
    lxc --> boot
    vm --> boot
    boot --> base
  end
  line --> ks
  doc -.->|"WARN: root-only feature"| rootstep["printed for root:<br/>pct set VMID --features ..."]
  base -->|"[tang_servers]"| tang["tang.yml<br/>Tang for Clevis unlock"]
  base -->|"[vms] with luks_devices"| luks["luks.yml<br/>LUKS2 + Clevis,<br/>formats blank disks only"]
  tang -.->|"key exchange at boot"| luks
  base -->|"ci_runner (default)"| runner["runner.yml<br/>gitlab-runner, docker executor"]
  base -->|"platform_k3s (optional)"| k3s["k3s.yml + helm<br/>gitlab-runner chart,<br/>kubernetes executor"]
  base -->|"services_registry (optional)"| reg["registry.yml<br/>zot: push registry +<br/>pull-through cache"]
  runner -.->|"builds push to<br/>(GitLab's own registry by default)"| reg
  k3s -.->|"mirrors docker.io, ghcr.io"| reg
  base -->|"host in services_apps"| deploy["deploy/<br/>stacks (reads this inventory)"]
  runner -.->|runs the pipelines of| deploy
  k3s -.->|runs the pipelines of| deploy
  subgraph life ["later, the same host"]
    patch["patch.yml<br/>snapshot, apt full-upgrade, reboot if needed"]
    dist["dist_upgrade.yml<br/>Debian 12 to 13"]
    rep["updates_report.yml + snapshot_report.yml<br/>read-only; weekly issue in CI"]
  end
  base -.-> life
  px["proxmox.yml<br/>the hypervisors: modules, sysctl"] -.-> prov
```

| Path | What |
|---|---|
| `inventory/` | every Proxmox guest (`##-name` files, see `inventory/README.md`), groups, vmid/node and host settings (`host_vars/`) |
| `bin/kickstart <host>` | **a new LXC or VM**: write its line into `inventory/0x-*`, then this creates it, bootstraps it and applies base (`playbooks/kickstart.yml`). It runs the doctor first and stops on a FAIL. `--check` previews, `--doctor` runs only the doctor, `bin/kickstart --free` suggests vmid, IP and node |
| `playbooks/doctor.yml` | read-only pre-flight per LXC, PASS/WARN/FAIL: vmid and name, feature flags an API token can't set (with the `pct set` command for root), token rights, template, storage (snapshots, free space, over 85% full), bridge, free address (ping, ARP, inventory), groups against the deploy repo's stacks, node RAM. Only GET calls, safe in CI |
| `scripts/proxmox-api-token.sh` | run as root on one Proxmox node: a minimal role, user and API token, prints the `.proxmox.json` template |
| `playbooks/provision.yml` | creates LXCs and VMs the inventory has and Proxmox doesn't; compares existing ones, never changes them. Hosts in `[vms]` go through `roles/proxmox_vm` |
| `playbooks/tang.yml` | Tang server for Clevis disk unlock on `[tang_servers]` (`roles/tang`), prints the thumbprint to pin. Its keys in `/var/lib/tang` are what unlocks the disks: the host needs a backup job |
| `playbooks/luks.yml` | LUKS2 data disks unlocked at boot by Clevis against Tang (`roles/luks_clevis`), on `[vms]` with `luks_devices` in host_vars. Formats only a completely blank device and only with `luks_format: true`; those tasks carry the tag `luks_format`, so `--skip-tags luks_format` never formats |
| `playbooks/bootstrap.yml` | one-time host setup: deploy user, key, `/opt/stacks`, sudo |
| `playbooks/base.yml` | base packages, apt holds, unattended security updates, Tailscale settings, Docker CE on `[docker_hosts]` |
| `playbooks/runner.yml` | **default CI path**: `gitlab-runner` from GitLab's apt repo on `[ci_runner]`, docker executor, registered with a `glrt-` token from vault |
| `playbooks/registry.yml` | **optional**: [zot](https://zotregistry.dev) on `[services_registry]` (`roles/zot`): Docker, a templated `config.json`, htpasswd users from vault, a systemd unit around a pinned image. A push registry and/or on-demand pull-through cache for docker.io and ghcr.io. Not needed with GitLab's built-in registry (the build default) |
| `playbooks/proxmox.yml` | the Proxmox nodes themselves (`proxmox_nodes`, as root): kernel modules and sysctls for k3s LXCs |
| `playbooks/k3s.yml` | **optional**: k3s servers (`platform_k3s`), one at a time: pinned version, `config.yaml` (token from vault), restart only on change, wait for Ready |
| `k3s/gitlab-runner.values.yaml.example` | **optional**: Helm values for the `gitlab-runner` chart, Kubernetes executor, with a commented note on registry mirrors for job and dind pods |
| `roles/k3s` options | `k3s_registry_mirrors` (e.g. zot as a pull-through cache), `k3s_registry_configs`, and `k3s_embedded_registry: true` (nodes share pulled images peer to peer, k3s's built-in Spegel mirror), all off by default |
| `playbooks/dist_upgrade.yml` | Debian 12 to 13, one host at a time, snapshot first; skips hosts with `apt_holds` |
| `playbooks/patch.yml` | full apt upgrade, one host at a time, snapshot first, reboot if needed |
| `playbooks/snapshot_report.yml` | read-only: every Proxmox snapshot per LXC, which tool made it, whether it gets pruned |
| `playbooks/updates_report.yml` | read-only: pending updates per host, fed by `scripts/host_updates_issue.py` into one GitLab issue |
| `scripts/list_lxc_ips.sh` | run on a node: prints inventory lines for LXCs you already have |
| `.gitlab-ci.yml` | validates (inventory graph, syntax check of every playbook) and runs the weekly updates report |

```
bin/kickstart --free                    # suggests vmid, IP, node for a new inventory line
bin/kickstart <host> --doctor           # read-only pre-flight (bin/kickstart --doctor: every LXC)
bin/kickstart <host> --check            # doctor + dry run, then without --check
ansible-playbook playbooks/base.yml --check --diff
ansible-playbook playbooks/patch.yml -e @.proxmox.json --limit <host>
```

`.proxmox.json` (gitignored) holds `proxmox_api_url`,
`proxmox_api_token_id` and `proxmox_api_token_secret`. The script above
prints it. Never commit it.

## VMs and encrypted data disks

A VM is a line in a group under `[vms]` (e.g. `[staging_vms]`), sizes as
`vm_*` (defaults in `group_vars/all.yml`), lists in host_vars:

```yaml
vm_extra_disks:
  - { slot: scsi1, size_gb: 8, serial: data1 }   # in the guest: /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1
```

`bin/kickstart <host>` then clones the node's Debian 13 cloud template
(`vm_templates`, made once per node: the API downloads the image, root on
the node imports it, the only root step), sets cloud-init through the API
(`deploy` user with the deploy key and sudo, static IP, DNS), resizes the
system disk, adds the extra disks, starts it, waits for cloud-init,
installs the QEMU guest agent, then runs bootstrap and base as `deploy`.
The doctor only knows LXCs and skips VMs.

An encrypted data disk with Clevis/Tang (host_vars of the VM; a
passphrase slot from vault as `vault_luks_passphrase` is the fallback
when Tang is gone):

```yaml
luks_format: true              # only for the first run on a blank disk
luks_devices:
  - device: /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1   # by-id: sdX names swap between boots
    name: data1
    fs: ext4
    mountpoint: /mnt/data1
    tang_url: http://<tang host>
    tang_thp: <thumbprint>     # optional pin, printed by playbooks/tang.yml
```

At boot the volume unlocks through Tang once the network is up
(`_netdev`, `clevis-luks-askpass`). Without Tang the VM still boots
(`nofail`) and keeps the volume locked; if Tang comes back within
`luks_unlock_timeout` (120 s) it unlocks by itself, later
`playbooks/luks.yml --skip-tags luks_format` unlocks and mounts it.

## Why it is split from deploy

Creating and patching a host is rare, root-ish and needs the Proxmox
API. Deploying a stack is routine, runs from CI and needs only SSH to the
deploy user. Keeping them apart means the CI token that deploys stacks
never needs the right to create or delete guests, and a bad inventory
edit is reviewed in the repo that owns hosts.

Applying anything to hosts (bootstrap, base, patch, upgrades) is run by
hand on purpose, not from CI: patching the GitLab host or the runner
restarts the thing that would run the job. CI only validates and reports.

## How deploy reads this inventory

`deploy/ansible.cfg` can list two inventory sources, later ones win:

```ini
[defaults]
inventory = ../infra/inventory, inventory/
```

so hosts, groups, `ansible_host`, `proxmox_node` and `proxmox_vmid` come
from here and deploy's own `inventory/` only adds stack variables and
secrets. In CI the job clones this repo next to deploy before running
Ansible, using the job token (this project must list deploy under
Settings > CI/CD > Job token permissions):

```yaml
before_script:
  - |
    rm -rf "$CI_PROJECT_DIR/../infra"
    git clone --quiet --depth 1 --branch "${INFRA_REF:-main}" \
      "https://gitlab-ci-token:${CI_JOB_TOKEN}@${CI_SERVER_HOST}/<group>/infra.git" \
      "$CI_PROJECT_DIR/../infra"
```

The sample `deploy/` in this repository still ships its own
self-contained `inventory/hosts.ini`, so it runs without infra. To switch
it over, make the two edits above, delete its `hosts.ini`/`groups.ini`
host lines, and keep `managed` in `99-organisational_groups` (deploy's
preflight asserts it matches the hosts that define stacks).

Secrets follow the same pattern in both repos: **one file per stack, one
`!vault` value per key**, next to the group that uses it:
`group_vars/production/vault_<stack>.yml` in deploy,
`group_vars/ci_runner/vault_gitlab_runner.yml` here. Only
`*.yml.example` files are committed.

```
ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
  --name vault_gitlab_runner_token 'glrt-REPLACE_ME'
```

## What is verified

Checked by running them: `ansible-inventory --graph`,
`ansible-playbook --syntax-check` on every playbook, `bash -n` on every
script, Jinja rendering of the k3s templates, and
`scripts/proxmox-api-token.sh` against a stand-in for `pveum`.

**Run on a real Proxmox VE 9.2 cluster in the private original
(2026-11-30), then ported here:** the doctor (an existing LXC, a new one
with keyctl, a missing template and `dir` storage), creating an LXC and a
cloud-init VM with `bin/kickstart`, `tang.yml`, and `luks.yml`: format,
Tang binding, reboot with automatic unlock, reboot with Tang down (boots,
stays locked, unlocks by itself when Tang returns), recovery after the
timeout, the passphrase slot, idempotent re-runs, and the guard refusing
a non-blank disk.

**Not run here** against a real Proxmox, a real GitLab or a real k3s: LXC
creation, snapshots, `patch.yml`, `dist_upgrade.yml`, `gitlab_runner`,
`k3s.yml`, the Helm values, and the real `pveum` commands.

**Only syntax-checked and rendered** (templates rendered with
`ansible ... -m template`, the zot `config.json` parsed, the k3s
`config.yaml` and `registries.yaml` loaded as YAML), never run on a host:
`roles/zot` and `registry.yml` (the pinned zot version and its config keys,
among them the `sync` content mapping, `accessControl` and the optional
`search.cve`, follow zot's docs but were not run), `k3s_embedded_registry` and
`k3s_registry_mirrors`/`k3s_registry_configs` (key names and the port from
memory of the k3s docs for the embedded registry mirror). The roles and
playbooks other than `gitlab_runner` and the first-node logic of `k3s`
come from a working private setup (with small edits while sanitizing); those two are new.
