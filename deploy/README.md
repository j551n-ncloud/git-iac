# deploy

This repo has the Ansible playbooks that update Docker Compose stacks on remote hosts over SSH.
A self-hosted GitLab CI pipeline runs them.

- A service is one `docker-compose.yml` in `compose/<name>/`.
- `inventory/host_vars/<host>.yml` lists the stacks of a host.
- A change of a stack on `main` snapshots the target and deploys that stack. See [What a merge deploys](#what-a-merge-deploys).
- Older snapshots are pruned after the deploy of that host succeeds. A failed deploy removes no snapshot.
- The next deploy which succeeds keeps only the newest three again, whatever state they hold.
- A host which keeps failing, or cannot be reached, gets one more snapshot per run. No limit applies until a deploy works.
- A deploy which works means any stack on that host. Stack A can fail three times. A later deploy of stack B then prunes, although A is still broken.
- `scripts/deploy_gitlab.sh` prunes after the container deploy, but before its `gitlab-ctl reconfigure` step.

> **Public fork.** This is a sanitized copy of a private repo. Hostnames, IP addresses
> (RFC 5737 documentation addresses), domains and credentials are placeholders.
> The stack list is a small selection.
> See [What to change if you fork this](#what-to-change-if-you-fork-this).

```mermaid
flowchart TB
  dev["you\n(admin workstation)"]

  subgraph gh["GitHub"]
    ciimagerepo["deploy-ci-image\nDockerfile + Actions workflow"]
    ghcr["ghcr.io/example-org/\ndeploy-ci-image"]
    ciimagerepo -->|push to main<br/>GitHub Actions builds| ghcr
  end

  subgraph gitlab_srv["self-hosted GitLab (runs on tools)"]
    repo["deploy repo\n.gitlab-ci.yml, .gitlab/ci/ + ci-image/"]
    runner["k3s-runner\nKubernetes executor, tag docker"]
    repo -->|triggers pipeline| runner
  end

  subgraph pve["Proxmox (node-1 / node-2)"]
    pveapi["Proxmox API\nVM.Snapshot + VM.Audit only\non the managed vmids"]
  end

  subgraph fleet["managed fleet"]
    a_t["host-a\nghost, homepage"]
    b_t["host-b\nvaultwarden"]
    c_t["host-c\nauth"]
    t_t["tools\ngitlab + dashboard"]
  end

  dev -->|git push| repo
  runner -->|pulls image, if-not-present| ghcr
  runner -->|snapshot before every deploy| pveapi
  runner -->|SSH as deploy user\ndocker compose up| a_t & b_t & c_t & t_t

  classDef external fill:#495057,color:#fff
  classDef control fill:#2d6a4f,color:#fff
  classDef target fill:#1d3557,color:#fff
  class gh,ciimagerepo,ghcr external
  class repo,runner,pveapi control
  class a_t,b_t,c_t,t_t target
```

## Quick reference

| | |
|---|---|
| Deploy one stack | merge to `main`, or the manual `deploy` job with `STACK_FILTER=<name>` |
| Deploy locally | `ansible-playbook -i inventory/ playbooks/deploy.yml --limit <host> -e stack_filter=<name>` |
| Check before deploying | `ansible-playbook -i inventory/ playbooks/preflight.yml --vault-password-file .vault_pass.txt` |
| Add a secret | `ansible-vault encrypt_string --vault-password-file .vault_pass.txt` |
| See the fleet | `ansible-playbook -i inventory/ playbooks/fleet_report.yml` |

## What a merge deploys

| Change | Result |
|---|---|
| `compose/<name>/` | Stack `<name>` deploys on each host which has it. Staging hosts are left out. |
| New or changed entry in `stacks` or `git_stacks` | That stack deploys on that host. |
| Other variable in `host_vars` | All stacks of that host deploy. |
| Changed `host_vars` file that the script cannot read | All stacks of that host deploy. |
| Removed stack entry | Nothing deploys. Nothing stops on the host. |
| `roles/`, `playbooks/`, `inventory/group_vars/` | Nothing deploys because of these files. |
| The inventory hosts file, for example a variable on a host line | Nothing deploys. The pipeline gives no note. |

To roll out a change in `roles/`, `playbooks/` or `group_vars/`, run the manual `deploy` job.
Stack changes in the same push still deploy automatically, with the new files.

The deploy stops before it touches a host if `stack_filter` has an unknown name.
A name is unknown if no host in scope has a stack with that name.
Write `STACK_FILTER` without spaces. The manual job stops if it contains a space.

The pipeline selects stacks and hosts as two separate lists.
A stack on two hosts deploys on both if both hosts are in the list.

## Before you change anything in here

CAUTION: Do not rename a stack directory. Its name is the compose project name and the prefix of volumes and networks. A rename orphans the data.

- **Keep `group_vars/` and `host_vars/` in `inventory/`.** In the repo root, Ansible ignores them and the run still exits with 0.
- **CI does not deploy `gitlab`**, because GitLab runs the pipeline. Deploy it locally with `scripts/deploy_gitlab.sh`.
- **CI runs on a k3s runner cluster** (Kubernetes executor, tag `docker`). [j551n-ncloud/k3s-lxc](https://github.com/j551n-ncloud/k3s-lxc) has the setup. It replaced the runner LXCs with the docker executor.
- The Helm values of the runner have a host alias for the registry (`registry.example.com -> 192.0.2.4`).
- **Each new host needs a Proxmox ACL entry.** Without it, the deploy stops with error `403`.

`playbooks/preflight.yml` checks the first two points: the directory names and the place of the variables.

## Backup files of a stack

A stack can have two optional files next to its compose file. `docker_stack` copies them to the host:

| File | Use |
|---|---|
| `backup-pre.sh` | The nightly backup runs it as root first. Use it for database dumps |
| `backup-exclude` | restic does not back up the paths in this file |

A change to these files does not recreate the stack. `compose/miniflux/` is a full example with a Postgres database. `compose/gitlab/` has a larger hook.
See the [backup guide](../docs/wiki/backups.md).

## The three kinds of stack

| Role | For | Example |
|---|---|---|
| `roles/docker_stack` | the normal case: a compose file this repo owns | `ghost`, `homepage`, `vaultwarden`, `auth` |
| `roles/git_stack` | a whole git repo is the deployable unit, pinned by commit, with an image overlay on top | `dashboard` on `tools` |
| `roles/gitlab_config` | settings that cannot go through compose at all | `gitlab` on `tools` |

`git_stack` is the part that the [`build`](../build) pipeline updates:

1. The pipeline builds the images and pushes them to the registry.
2. It opens a merge request here. The request changes the `version:` pin and the image tags in `compose/dashboard/docker-compose.yml`.
3. The merge deploys the change.

## What to change if you fork this

| Where | What |
|---|---|
| `inventory/hosts.ini` | every host and address |
| `inventory/host_vars/*.yml` | which stacks run where, plus `proxmox_node`/`proxmox_vmid` |
| `inventory/group_vars/production/vault.yml.example` | copy to `vault.yml`, encrypt it, fill it in |
| `inventory/group_vars/production/vault_dashboard.yml.example` | same, for the git_stack |
| `roles/host_bootstrap/defaults/main.yml` | `deploy_public_key` is a placeholder |
| `ci-image/Dockerfile` | published to `ghcr.io/example-org/deploy-ci-image` |
| `compose/*/` | the stacks themselves |
| `inventory/host_vars/host-b.yml` | `vaultwarden_admin_enabled: false` keeps Vaultwarden's `/admin` page off. Set it to `true` for one deploy when you need the page, then set it back |

The header of `.gitlab-ci.yml` explains the CI/CD variables:
`ANSIBLE_VAULT_PASSWORD`, `SSH_PRIVATE_KEY`, `PROXMOX_*` and `GITLAB_API_TOKEN`.
No tracked file contains their values.

## Reading the infra inventory

This sample has its own `inventory/hosts.ini`. In the full setup, [`infra`](../infra) owns the host list:

1. Set `inventory = ../infra/inventory, inventory/` in `ansible.cfg`.
2. Let CI clone infra next to this repo with the job token.

The inventory of this repo then adds only stack variables and secrets.
Put secrets in `inventory/group_vars/production/vault_<stack>.yml`. Use one file per stack and one `!vault` value per key.
Commit only the `.yml.example` files.
See [infra/README.md](../infra/README.md#how-deploy-reads-this-inventory) and the [tutorial](../docs/proxmox-tutorial.md).

## Documentation

| | |
|---|---|
| [ARCHITECTURE.md](ARCHITECTURE.md) | system overview, repo layout, how a deploy happens, secrets |
| [ROADMAP.md](ROADMAP.md) | what is managed, what deliberately is not, and why |

## License

MIT, see [LICENSE](LICENSE).
