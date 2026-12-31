# Reference

## Files and configuration

| Path | What |
|---|---|
| `infra/inventory/` | hosts, one line each, in numbered files; group classes in `group_vars/` |
| `infra/bin/kickstart` | create, bootstrap and base a host from its inventory line |
| `infra/playbooks/` | doctor, provision, bootstrap, base, runner, registry, k3s, tang, luks, backup, nfs, pbs, proxmox, patch, dist_upgrade, reports |
| `infra/roles/` | `base`, `docker`, `tailscale`, `host_bootstrap`, `proxmox_lxc`, `proxmox_vm`, `proxmox_snapshot`, `proxmox_host`, `gitlab_runner`, `zot`, `k3s`, `tang`, `luks_clevis`, `restic_backup`, `nfs_export`, `pbs` |
| `deploy/compose/` | one directory per stack |
| `deploy/inventory/host_vars/` | which stacks run on which host |
| `deploy/inventory/group_vars/<env>/vault_<stack>.yml` | per-stack secrets (`.example` files here) |
| `build/projects/` | image sources as submodules |
| `netboot/` | optional: installs new Proxmox VE nodes over the network (its own README) |
| `build/tests/`, `deploy/tests/`, `infra/tests/` | tests that need no host and no secret |
| `.github/workflows/` | gitleaks and the tests on every pull request |
| `docs/proxmox-tutorial.md` | the walkthrough |

## Lifecycle

| When | What |
|---|---|
| on every pull request | unit tests, restic tests, shellcheck, gitleaks |
| on merge | auto-deploy of the changed stacks, snapshot first |
| daily | image update MRs (patch/minor auto-merge), CVE scan of the pinned images |
| each night | restic backup of `/DATA` |
| weekly | pending host updates in one issue |
| by hand | `patch.yml`, `dist_upgrade.yml`, `proxmox.yml`, a node install with `netboot/`, rollback, root-only Proxmox steps |

## Settings per host or group

All are optional. The defaults are in the roles.

| Variable | Where | Default | What |
|---|---|---|---|
| `proxmox_snapshot_skip` | infra and deploy host_vars | `false` | no snapshot before patch, dist_upgrade and deploy, for guests that Proxmox cannot snapshot |
| `deploy_user_sudo` | infra host_vars | `true` in `[base]` | `false`: base, patch, dist_upgrade and backup skip the host with a hint to run it as root |
| `restic_backup_host_excludes` | infra host_vars | `[]` | extra restic excludes for this host |
| `nfs_exports` | infra host_vars, `[nfs_servers]` | `[]` | NFS exports, one file each in `/etc/exports.d` |
| `discard` | an entry of `luks_devices` | `false` | TRIM through LUKS (`discard` in crypttab, allowed on the open volume) |
| `tang_new_url`, `tang_new_thp` | an entry of `luks_devices` | unset | move to a new Tang, see `infra/README.md`; nothing is bound while `tang_new_thp` is empty |
| `luks_tang_verify`, `luks_tang_remove_old` | `-e` only | `false` | prove the new Tang slots; remove the old binding after a proof |
| `pbs_datastore`, `pbs_datastore_path` | infra host_vars, `[pbs_servers]` | `Backup`, `/mnt/datastore` | the PBS datastore on the LXC mount point |
| `pbs_timezone` | infra host_vars, `[pbs_servers]` | empty | timezone for GC and verify; empty leaves it as it is |
| `proxmox_host_nfs_mounts` | infra host_vars of a node | `[]` | NFS mounts on the node, to bind into unprivileged LXCs |
| `proxmox_host_no_subscription_repos` | `group_vars/proxmox_nodes.yml` | `true` | PVE 9 repos: no-subscription on, enterprise off |
| `proxmox_host_remove_nag` | `group_vars/proxmox_nodes.yml` | `false` | removes the subscription popup, again after every update |
| `vaultwarden_admin_enabled` | deploy host_vars | `false` | renders `ADMIN_TOKEN`, which turns on Vaultwarden's `/admin` page |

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
| `CVE_BACKEND` | `trivy` | daily scan: `trivy` scans the pinned images from the registry, `harbor` reads Harbor's results for them |
| `TRIVY_SEVERITY` | `HIGH,CRITICAL` | severities reported |
| `TRIVY_FAIL_ON` | unset | makes the build-time check a gate, e.g. `CRITICAL` |
| `CVE_ISSUE_ON` | `fixable` | what opens an issue: `fixable` or `critical` |
