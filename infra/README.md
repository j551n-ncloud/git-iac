# infra

This repo defines the Proxmox guests and prepares them. It also updates them.
The stacks that run on the guests are in [`deploy/`](../deploy), which can read this inventory.

| Repo | What it does |
|---|---|
| **infra** (this) | Hosts: creation, bootstrap, packages, security updates, backups and Debian upgrades. It also has the CI runner, and optionally zot or Harbor, and k3s |
| [**deploy**](../deploy) | Stacks: the compose projects on the hosts |

- For the full procedure, see the [tutorial](../docs/proxmox-tutorial.md).
- For file backups, see the [backup guide](../docs/wiki/backups.md).

> **Sample inventory.** All addresses (`192.168.1.x`), nodes (`pve1` to `pve3`) and
> host names (`app1`, `runner1`, `k3s1`) are examples.
> See [What is verified](#what-is-verified) for the tested parts.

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
  px["proxmox.yml<br/>the hypervisors: package repos,<br/>modules, sysctl, NFS mounts"] -.-> prov
  nfs["nfs.yml<br/>NFS exports on [nfs_servers]"] -.-> px
```

## Files

| Path | What |
|---|---|
| `inventory/` | every Proxmox guest (`##-name` files, see `inventory/README.md`), groups, vmid/node and host settings (`host_vars/`) |
| `bin/kickstart <host>` | **a new LXC or VM**: write its line into `inventory/0x-*`, then this creates it, bootstraps it and applies base (`playbooks/kickstart.yml`). It runs the doctor first and stops on a FAIL. `--check` previews, `--doctor` runs only the doctor, `bin/kickstart --free` suggests vmid, IP and node |
| `bin/adopt` | **a host or a stack that already runs**: adds the inventory line, the deploy user, and the compose file and encrypted values in `deploy`. It does not restart or deploy. See the [migration guide](../docs/migration.md) |
| `playbooks/doctor.yml` | read-only pre-flight per LXC, PASS/WARN/FAIL: vmid and name, feature flags an API token cannot set (with the `pct set` command for root), token rights, template, storage (snapshots, free space, over 85% full), bridge, free address (ping, ARP, inventory), groups against the deploy repo's stacks, node RAM. Only GET calls, safe in CI |
| `scripts/proxmox-api-token.sh` | run as root on one Proxmox node: a minimal role, user and API token, prints the `.proxmox.json` template |
| `playbooks/provision.yml` | creates LXCs and VMs the inventory has and Proxmox does not; compares existing ones, never changes them. Hosts in `[vms]` go through `roles/proxmox_vm` |
| `playbooks/tang.yml` | Tang server for Clevis disk unlock on `[tang_servers]` (`roles/tang`), prints the thumbprint to pin. Its keys in `/var/lib/tang` are what unlocks the disks: the host needs a backup job |
| `playbooks/luks.yml` | LUKS2 data disks unlocked at boot by Clevis against Tang (`roles/luks_clevis`), on `[vms]` with `luks_devices` in host_vars. Formats only a completely blank device and only with `luks_format: true`. The same rule applies to the filesystem inside the open volume. The format tasks carry the tag `luks_format`, so `--skip-tags luks_format` never formats |
| `playbooks/bootstrap.yml` | one-time host setup: deploy user, key, `/opt/stacks`, sudo |
| `playbooks/base.yml` | base packages, apt holds, unattended security updates, Tailscale settings, Docker CE on `[docker_hosts]` |
| `playbooks/backup.yml` | nightly restic backup of `/DATA` to S3 on `[backup_hosts]` (`roles/restic_backup`): systemd timer, SQLite copies, `backup-pre.sh` and `backup-exclude` from the deploy repo, retention, monthly check, optional GitLab issue on failure. Covers only `/DATA`. The sample stacks that keep data elsewhere (Ghost, Vaultwarden) are not covered until you move their data. The GitLab hook needs its host in `[backup_hosts]` |
| `playbooks/nfs.yml` | NFS exports on `[nfs_servers]` (`roles/nfs_export`, `nfs_exports` in host_vars), one file per export in `/etc/exports.d`. The client side is `proxmox_host_nfs_mounts` (run by `proxmox.yml`): an fstab mount on the Proxmox node, which you bind into an unprivileged LXC with `pct set`, because such an LXC cannot mount NFS itself |
| `playbooks/pbs.yml` | Proxmox Backup Server on `[pbs_servers]` (`roles/pbs`, Debian 13 LXC): no-subscription repo with a pinned keyring checksum, enterprise repo off, one datastore on a mount point, GC and verify jobs, timezone, and the user and ACL the PVE storage logs in with. The datastore mount point and the user's password are set by hand, see the playbook and the role defaults. Pruning stays in the PVE backup jobs |
| `playbooks/runner.yml` | **default CI path**: `gitlab-runner` from GitLab's apt repo on `[ci_runner]`, docker executor, registered with a `glrt-` token from vault |
| `playbooks/registry.yml` | **optional**: [zot](https://zotregistry.dev) on `[services_registry]` (`roles/zot`): Docker, a templated `config.json`, htpasswd users from vault, a systemd unit around a pinned image. A push registry and/or on-demand pull-through cache for docker.io and ghcr.io. Not needed with GitLab's built-in registry (the build default) |
| `playbooks/harbor.yml` | **optional**, instead of zot on the same host (`registry_kind: harbor`): [Harbor](https://goharbor.io) on `[services_registry]` (`roles/harbor`). It uses Harbor's own online installer (pinned, two checksums), a templated `harbor.yml`, a systemd unit with a clean start, and a health wait. Through the API it creates proxy-cache projects for docker.io and ghcr.io, a push project, an optional robot account and the garbage collection schedule. Refuses upgrades unless `harbor_allow_upgrade: true`. Needs about 4 GB of RAM. **Only syntax and render checked, not run** |
| `playbooks/proxmox.yml` | the Proxmox nodes themselves (`proxmox_nodes`, as root): kernel modules and sysctls for k3s LXCs, the no-subscription package repos (PVE 9), and the optional subscription popup removal (`proxmox_host_remove_nag`) |
| `playbooks/k3s.yml` | **optional**: k3s servers (`platform_k3s`), one at a time: pinned version, `config.yaml` (token from vault), restart only on change, wait for Ready |
| `k3s/gitlab-runner.values.yaml.example` | **optional**: Helm values for the `gitlab-runner` chart, Kubernetes executor, with a commented note on registry mirrors for job and dind pods |
| `roles/k3s` options | `k3s_registry_mirrors` (e.g. zot as a pull-through cache), `k3s_registry_configs`, and `k3s_embedded_registry: true` (nodes share pulled images peer to peer, k3s's built-in Spegel mirror), all off by default |
| `playbooks/dist_upgrade.yml` | Debian 12 to 13, one host at a time, snapshot first; skips hosts with `apt_holds` |
| `playbooks/patch.yml` | full apt upgrade, one host at a time, snapshot first, reboot if needed |
| `playbooks/snapshot_report.yml` | read-only: every Proxmox snapshot per LXC, which tool made it, whether it gets pruned |
| `playbooks/updates_report.yml` | read-only: pending updates per host, fed by `scripts/host_updates_issue.py` into one GitLab issue |
| `scripts/list_lxc_ips.sh` | run on a node: prints inventory lines for LXCs you already have |
| `.gitlab-ci.yml` | validates (inventory graph, syntax check of every playbook) and runs the weekly updates report |

## Commands

```
bin/kickstart --free                    # suggests vmid, IP, node for a new inventory line
bin/kickstart <host> --doctor           # read-only pre-flight (bin/kickstart --doctor: every LXC)
bin/kickstart <host> --check            # doctor + dry run, then without --check
ansible-playbook playbooks/base.yml --check --diff
ansible-playbook playbooks/patch.yml -e @.proxmox.json --limit <host>
```

`.proxmox.json` holds `proxmox_api_url`, `proxmox_api_token_id` and `proxmox_api_token_secret`.
`scripts/proxmox-api-token.sh` prints this file. Git ignores it.

WARNING: Do not commit `.proxmox.json`. It gives access to the Proxmox API.

## VMs and encrypted data disks

A VM is one line in a group under `[vms]`, for example `[staging_vms]`.
The sizes are `vm_*` variables with defaults in `group_vars/all.yml`. Lists go in `host_vars`:

```yaml
vm_extra_disks:
  - { slot: scsi1, size_gb: 8, serial: data1 }   # in the guest: /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1
```

`bin/kickstart <host>` does these steps for a VM:

1. It clones the Debian 13 cloud template of the node (`vm_templates`).
2. It sets cloud-init through the API: the `deploy` user with key and sudo, a static IP address, and DNS.
3. It resizes the system disk and adds the extra disks.
4. It starts the VM and waits for cloud-init.
5. It installs the QEMU guest agent.
6. It runs bootstrap and base as `deploy`.

You make the template one time per node. The API downloads the image, and root on the node imports it.
This import is the only step that needs root. The doctor checks only LXCs and skips VMs.

An encrypted data disk uses Clevis and Tang. Tang is a server that helps to unlock the disk at boot.
Put these settings in the `host_vars` of the VM.
A passphrase from the vault (`vault_luks_passphrase`) is the fallback if Tang is not available:

```yaml
luks_format: true              # only for the first run on a blank disk
luks_devices:
  - device: /dev/disk/by-id/scsi-0QEMU_QEMU_HARDDISK_drive-scsi1   # by-id: sdX names swap between boots
    name: data1
    fs: ext4
    mountpoint: /mnt/data1
    tang_url: http://<tang host>
    tang_thp: <thumbprint>     # optional pin, printed by playbooks/tang.yml
    discard: true              # optional: TRIM through LUKS (SSD, thin pool)
```

CAUTION: Set `luks_format: true` only for the first run on a blank disk. Formatting deletes all data.
If the first run stops before the filesystem exists, keep `luks_format: true` for the next run.

The role makes the filesystem only in an open volume that has no signature. This also needs `luks_format: true`.
Without it, the run stops at an empty volume.

The volume unlocks through Tang when the network is available (`_netdev`, `clevis-luks-askpass`).
Without Tang, the VM starts (`nofail`) and the volume stays locked.
If Tang returns within `luks_unlock_timeout` (120 s), the volume unlocks automatically.
After that time, run `playbooks/luks.yml --skip-tags luks_format` to unlock and mount it.

More behavior of the role:

- crypttab sets `tries=10`. With several disks, systemd tries the key of one disk on the next, and each wrong try counts.
- Docker starts only after the LUKS mount points are mounted (`RequiresMountsFor` drop-in).
  Without this, a container can write into the empty directory on the system disk.
- With `discard: true`, crypttab gets `discard` and the open volume gets `cryptsetup refresh --allow-discards`.

### Move to a new Tang

Use this to move the Tang server, for example to another host.
The old binding stays until the new one is proven. Nothing here reboots a host
or closes a disk.

Terms:

| Term | Meaning |
|------|---------|
| Slot | One LUKS key slot. Slot 0 is the passphrase. Clevis slots hold a Tang binding. |
| Binding | A Clevis slot that unlocks the disk through one Tang URL. |
| Prove | Get the key of one slot from its Tang and test it with `cryptsetup open --test-passphrase`. The disk stays open. The key is never shown or stored. |

CAUTION: Remove the old binding only after the prove step passed. After the
removal, only the new Tang and the passphrase unlock the disk.

1. Add the new Tang to every device in host_vars. `tang_url` stays the old Tang.

   ```yaml
   tang_new_url: https://tang.example.com
   tang_new_thp: ""     # empty: the new Tang is not bound yet
   ```

2. Get the thumbprint of the new Tang from the Tang host. Put it in `tang_new_thp`.
3. Bind the new Tang. The old binding stays.
   `ansible-playbook playbooks/luks.yml --limit <host> --skip-tags luks_format --vault-password-file .vault_pass.txt`
4. Prove each new slot.
   `... -e luks_tang_verify=true`
5. Test a real boot unlock with the old Tang switched off. Keep the passphrase ready.
6. Remove the old binding. This is the only step that deletes a slot.
   `... -e luks_tang_remove_old=true`
7. Edit host_vars. Put the new values into `tang_url` and `tang_thp`. Delete `tang_new_url` and `tang_new_thp`.

Rules the role follows:

- It never binds a Tang without a pin in a move (`tang_new_thp` is required).
- It never removes a slot of any other URL than `tang_url`.
- It refuses to remove when the new slot does not unlock or the passphrase fails.
- `clevis luks unbind` refuses a slot without a Clevis token, so slot 0 is safe.
- Step 6 without step 7 binds nothing again. A normal run after step 6 and before step 7 would bind the old Tang again, so do step 7 at once.

HTTPS needs working DNS and the CA certificates at unlock time. Clevis calls
`curl -sfg`, which uses the system CA store, and the VM clock must be right.

If the Tang is down at boot, the host still boots (`nofail`). `clevis-luks-askpass`
retries until `luks_unlock_timeout` (120 s), then `systemd-cryptsetup` gives up.
The mount and Docker then wait without a timeout. They start by themselves once
the device appears. To unlock by hand, run `sudo systemctl restart
systemd-cryptsetup@<name>` when Tang is back, or `sudo cryptsetup open <device>
<name>` with the passphrase from the vault (`vault_luks_passphrase`).

Test without a host: `bash tests/luks_tang_e2e.sh` runs the role logic against stub
`clevis` and `cryptsetup` commands. It tests the order and the refusals. It does
not test a real Tang or a real LUKS device.

## Why it is split from deploy

Host creation and patching are rare, and they need high privileges and the Proxmox API.
Stack deployment is frequent. It runs from CI and uses SSH to the deploy user.
Thus, the CI token that deploys stacks does not need the right to create or delete guests.
A bad inventory change gets its review in the repo that owns the hosts.

Run bootstrap, base, patch and upgrades manually, not from CI.
Patching the GitLab host or the runner can restart the system that runs the job.
CI only validates and reports.

## How deploy reads this inventory

`deploy/ansible.cfg` can list two inventory sources. The later source has priority:

```ini
[defaults]
inventory = ../infra/inventory, inventory/
```

Hosts, groups, `ansible_host`, `proxmox_node` and `proxmox_vmid` come from this repo.
The inventory of deploy adds only stack variables and secrets.

In CI, the job clones this repo next to deploy with the job token.
Add deploy to the allowed projects in Settings > CI/CD > Job token permissions:

```yaml
before_script:
  - |
    rm -rf "$CI_PROJECT_DIR/../infra"
    git clone --quiet --depth 1 --branch "${INFRA_REF:-main}" \
      "https://gitlab-ci-token:${CI_JOB_TOKEN}@${CI_SERVER_HOST}/<group>/infra.git" \
      "$CI_PROJECT_DIR/../infra"
```

The sample `deploy/` has its own `inventory/hosts.ini`, so it runs without infra.
To use infra instead:

1. Make the two changes above.
2. Delete the host lines in `hosts.ini` and `groups.ini` of deploy.
3. Keep `managed` in `99-organisational_groups`. The preflight of deploy compares it with the hosts that have stacks.

Both repos use the same pattern for secrets: **one file per stack, one `!vault` value per key**.
Each file is next to the group that uses it:

- `group_vars/production/vault_<stack>.yml` in deploy
- `group_vars/ci_runner/vault_gitlab_runner.yml` in infra

Commit only the `*.yml.example` files.

```
ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
  --name vault_gitlab_runner_token 'glrt-REPLACE_ME'
```

## What is verified

**Run here:** `ansible-inventory --graph`, `ansible-playbook --syntax-check` on each playbook,
`bash -n` on each script, Jinja rendering of the k3s templates, and
`scripts/proxmox-api-token.sh` against a stand-in for `pveum`.

**Run on a Proxmox VE 9.2 cluster in the private original (2026-11-30), then copied here:**

- The doctor: an existing LXC, a new LXC with keyctl, a missing template and `dir` storage
- The creation of an LXC and a cloud-init VM with `bin/kickstart`
- `tang.yml`
- `luks.yml`: format, Tang binding, and a reboot with automatic unlock
- `luks.yml` without Tang: the VM starts, the volume stays locked and unlocks when Tang returns
- Recovery after the timeout, the passphrase slot, repeated runs without changes, and the refusal to format a disk that is not blank

**Run in the private original (2026-12-11 to 12-19), then copied here:**

- The move to a new Tang on a VM with 3 LUKS disks: bind, prove, two reboots, removal of the old binding
- `tries=10`, `discard`, and Docker waiting for the LUKS mounts
- `pbs.yml` on a new PBS 4.2 LXC, with one test backup
- journald `ReadKMsg=no` on 3 k3s LXCs, the masked `systemd-ssh-generator`, and `nfs_export` on a fresh Debian 13 VM

**Run each night in the private original since 2026-12-01, then copied here:**
`backup.yml` on 7 hosts, a restore test on all 7 hosts (2026-12-03), and the first weekly prune, clean on all 7 hosts (2026-12-06).
The failure alert opens a GitLab issue, comments on a repeat failure and closes it on success.
The copy here has not run against real storage.

**Run in CI on every pull request** (`infra/tests`, the `test` job and `.github/workflows/tests.yml`):
the restic templates rendered, unit tests for `restic-sqlite-dump` and `restic-backup-notify`,
backup, restore, a failed hook, retention and the read check against a local restic repository, and shellcheck.
`tests/luks_tang_e2e.sh` runs the Tang move against stub `clevis` and `cryptsetup`: bind, prove, removal and every refusal.
`tests/luks_inside_e2e.sh` runs the filesystem step against stub `blkid` and `mkfs.ext4`.
`tests/snapshot_e2e.sh` runs `roles/proxmox_snapshot` against a fake Proxmox API: what it takes and what it prunes.
It also runs `deploy/playbooks/deploy.yml` with stub stack roles: only a host whose deploy succeeds is pruned.

**Also tested:** LXC creation, snapshots, `patch.yml`, `dist_upgrade.yml`, `gitlab_runner`,
`k3s.yml`, the Helm values, `roles/zot`, `registry.yml`, `k3s_embedded_registry`,
`k3s_registry_mirrors` and `k3s_registry_configs`.

**Harbor, tested on one LXC (2026-12-04, Debian 13, plain HTTP):** install, API setup, a second run without changes,
push with the robot account, pull through both caches, no anonymous pull from `library`, a Docker restart, a reboot and the upgrade refusal.
**Not tested:** TLS, an upgrade with `harbor_allow_upgrade`, and a `harbor.yml` change on a running install.
