# Reference

## Files and configuration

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

## Lifecycle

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
