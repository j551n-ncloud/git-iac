# What is verified

| Where | What |
|---|---|
| **In production, in the private original** | creating LXCs with `bin/kickstart`, bootstrap, base and unattended upgrades, `patch.yml`, deploy with snapshot and auto-deploy, the image update MRs, build with Harbor and its CVE scan, k3s runners |
| **Run on a real Proxmox in the private original, then ported** | the doctor, cloud-init VMs, Tang, LUKS with Clevis including reboot, Tang down, recovery and the refusal to format a non-blank disk (2026-11-30, see [infra/README.md](../../infra/README.md#what-is-verified)) |
| **Run nightly in the private original since 2026-12-01, then ported** | restic backup of `/DATA` to S3 on 7 hosts; a restore test on all 7 hosts (2026-12-03); the first weekly prune, clean on all 7 hosts (2026-12-06); the failure alert, which opens a GitLab issue, comments on a repeat failure and closes it on success |
| **Disaster recovery in the private original** | Vaultwarden restored from restic onto another machine and started there; login, export and import work (2026-12-06) |
| **Run in the private original, then ported (2026-12-07)** | `dist_upgrade.yml` (Debian 12 to 13 on the edge nodes and one VM, 2026-11-23 to 11-27); the `docker` role replacing Debian's `docker.io` with Docker CE (2026-11-27); `patch.yml` and `deploy.yml` with `proxmox_snapshot_skip` on a VM with passthrough disks and an LXC on directory storage; the `--check` fixes in `patch.yml`; the `proxmox_host` module check on 3 PVE 9.3 nodes (2026-12-06); the deploy health check that accepts finished one-shot containers; the Vaultwarden admin page off (2026-12-06); `check_image_updates.py` keeping MRs and issues open on a registry failure and reusing an open MR's branch; the separate lock for manual rebuilds; the `proxmox_host` package repos and the subscription popup removal on 3 PVE 9.3 nodes (2026-12-06); `nfs_export` and `proxmox_host_nfs_mounts`, a NAS VM exporting media to a node that binds it into an unprivileged LXC (since 2026-11-27); `netboot`, a VM installed PVE 9.3-1 twice from the menu (2026-12-06) |
| **Run in the private original, then ported (2026-12-21)** | the move to a new Tang on a VM with 3 LUKS disks: bind next to the old Tang, prove, two reboots, then removal of the old binding (2026-12-14); `tries=10` in crypttab (second reboot: 4 wrong tries, all disks open); `discard` on one LUKS disk (2026-12-14); Docker waiting for the LUKS mounts, after a boot race on the same VM (2026-12-11); the `pbs` role, a PBS 4.2 LXC rebuilt on Debian 13 with one test backup (2026-12-11); journald `ReadKMsg=no` on 3 k3s LXCs (2026-12-11); the masked `systemd-ssh-generator` and `nfs_export` on a fresh Debian 13 VM (2026-12-11); `check_image_updates.py` with `registry.gitlab.com` and Immich tags read from the pin (2026-12-19) |
| **Only in unit tests** | the retry on a registry 429 in `check_image_updates.py` and the pull retry in `docker_stack` (no rate limit hit since 2026-12-20) |
| **Run here** | `ansible-inventory --graph`, `--syntax-check` on every playbook, `bash -n` on every script, Jinja rendering of the k3s templates, the unit tests in `build/` and `deploy/`, `proxmox-api-token.sh` against a stand-in for `pveum` |
| **Run here in CI** | the infra restic tests (templates, unit tests, end to end, shellcheck), the Tang move against stub `clevis` and `cryptsetup` (`infra/tests/luks_tang_e2e.sh`), and the build and deploy unit tests, on every pull request (`.github/workflows/tests.yml`) |
| **Tested** | the `gitlab_runner` role, the first-node handling in `k3s`, the `zot` role, the k3s registry mirror options, the Trivy jobs, the `harbor` role on plain HTTP (2026-12-04) |
| **Not tested** | the `harbor` role with TLS, its upgrade path, and a `harbor.yml` change on a running install |

Details per repo: [infra/README.md](../../infra/README.md#what-is-verified),
[build/README.md](../../build/README.md#cve-scanning).

## Sanitized copy

- Hostnames, domains, registry URLs, group names and account names are placeholders (`example.com`, `example-org`).
- IP addresses are documentation addresses. The inventory of `infra/` uses `192.168.1.x` and names such as `pve1`, `app1` and `runner1`.
- Replace these addresses and names with your values.
- The repo contains no secrets. Vault files are `.example` files with `CHANGE-ME` or `REPLACE_ME` values.
- Credentials of the pipelines are CI/CD variables. The header of each `.gitlab-ci.yml` explains them.
- `build/` has two sample projects. `deploy/` has a small selection of stacks
  (`ghost`, `homepage`, `vaultwarden`, `auth`, `gitlab`, `dashboard`, and the unassigned database example `miniflux`).

The READMEs of `deploy` and `build` have a section "What to change if you fork this".
