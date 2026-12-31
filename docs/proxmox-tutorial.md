# Run it on your own Proxmox

From an empty Proxmox to a GitLab runner that deploys your stacks, using
the [`infra/`](../infra) repo of this project. The default path is **one
LXC as GitLab runner**. A three-node k3s runner cluster is an optional,
heavier second path (section 9). Between the runner and the app hosts it
sets up where the images live (section 5): GitLab's own registry by default,
or optionally your own zot or Harbor.

> **What is verified.** This setup has been tested: creating LXCs,
> snapshots, patching, the Debian upgrade, the `gitlab_runner` role,
> `k3s.yml` and the Helm values, the `zot` registry, the k3s embedded
> registry mirror, the Trivy CI jobs and the `harbor` role on plain HTTP.
> Harbor with TLS and its upgrade path are not tested. Your environment will differ, so
> use `--check` and snapshots as your safety net.

```mermaid
flowchart LR
  line["inventory line<br/>runner1 / app1 / k3s1"]
  tok["scripts/proxmox-api-token.sh<br/>(once, on a node)"]
  ks["bin/kickstart HOST"]
  prov["provision<br/>LXC via API"]
  boot["bootstrap<br/>deploy user + key"]
  base["base<br/>packages, updates, docker"]
  runner["runner.yml<br/>gitlab-runner LXC<br/>(default)"]
  reg["registry<br/>GitLab built-in (default)<br/>or zot via registry.yml"]
  k3s["proxmox.yml + k3s.yml<br/>+ helm chart<br/>(optional)"]
  dep["deploy repo<br/>reads this inventory,<br/>stacks on app hosts"]

  tok -.->|.proxmox.json| ks
  line --> ks --> prov --> boot --> base
  base -->|ci_runner| runner
  base -->|platform_k3s| k3s
  base -->|services_apps| dep
  runner -->|build pushes images| reg
  reg -.->|pulled at deploy time| dep
  runner -->|runs pipelines| dep
  k3s -->|runs pipelines| dep
```

## 0. Prerequisites

- A Proxmox VE 8 or 9 node or cluster, with storage that can **snapshot**
  (LVM-thin, ZFS or btrfs; plain directory storage cannot, and
  `patch.yml` fails closed without a snapshot).
- A Debian 13 container template: `pveam update && pveam download local <name>`
  on a node, then `pveam list local` shows the exact file name.
- A static address range on the LAN that your DHCP server does not hand out.
- A GitLab: gitlab.com or your own instance, with a project to build and
  deploy from.
- A workstation with Python 3, `git`, `ssh` and `ping`. This is the
  Ansible controller; it must reach the Proxmox API (8006) and the new
  containers over SSH (22).
- An SSH key pair for the deploy user, for example:

  ```
  ssh-keygen -t ed25519 -f ~/.ssh/infra_deploy -C deploy
  ssh-add ~/.ssh/infra_deploy
  ```

  Keep the private half in `ssh-agent` (or `~/.ssh/config`). The public half
  goes into the inventory in step 2.

```
git clone <this repo> && cd git-iac/infra
python3 -m venv .venv && . .venv/bin/activate
pip install ansible-core
ansible-galaxy collection install -r requirements.yml
```

## 1. Create the Proxmox API token

Copy `infra/scripts/proxmox-api-token.sh` to one Proxmox node and run it
as root. It creates a role with the minimal privileges the playbooks
need, a user `infra@pve`, an API token with privilege separation, and the
ACL. It is idempotent; read its header for the privilege list and the
points it could not verify.

```
scp scripts/proxmox-api-token.sh root@<node>:
ssh root@<node> 'bash proxmox-api-token.sh' > .proxmox.json
chmod 600 .proxmox.json
```

Proxmox prints the token secret **once**, and the script puts it into the
JSON on stdout. `.proxmox.json` is gitignored: keep it that way, and
store a copy in a password manager. If you lose it, run the script again
with `--rotate`.

Check it:

```
curl -sk -H "Authorization: PVEAPIToken=$(jq -r .proxmox_api_token_id .proxmox.json)=$(jq -r .proxmox_api_token_secret .proxmox.json)" \
  "$(jq -r .proxmox_api_url .proxmox.json)/api2/json/version"
```

If creating a privileged container (k3s, section 9) is answered with a
403, that is the Proxmox rule that some container features are
`root@pam` only; see the script header. The same rule covers `keyctl`,
which is why `lxc_features` defaults to `nesting=1` (enough for Docker).
If a container needs `keyctl`, add it afterwards as root on the node:
`pct set <vmid> --features nesting=1,keyctl=1`, then restart it.

## 2. Fill in the inventory

Change the files in the table below. Everything is an example until you change it.
There is no setup wizard. The inventory is the setup, see [ADR 0002](adr/0002-no-setup-wizard.md).

| File | Change |
|---|---|
| `inventory/group_vars/all.yml` | `deploy_public_key` (your public key), `lxc_gateway`, `lxc_nameserver`, `lxc_bridge`, `lxc_storage`, `lxc_template`, the address pool |
| `inventory/05-proxmox` | your node names (exactly as the Proxmox UI shows them) and their addresses; `ansible_user` is root for these |
| `inventory/group_vars/ci_runner/vars.yml` | `gitlab_runner_url` |
| `inventory/0x-*` | your hosts, one line each |

A host is one line: `name  ansible_host=...  proxmox_node=...  proxmox_vmid=...`
plus only the sizes that differ from its group (`lxc_memory=4096`). Group
defaults live in `group_vars/` (a class system: `all.yml`, then the
group, then the line). A stopped host stays in its group, commented out
with a reason. See `inventory/README.md`.

```
ansible-inventory --graph        # groups resolve as you intended?
```

## 3. Find a free vmid, address and node

```
bin/kickstart --free
```

It reads the cluster through the API and prints the next vmid, free
addresses from your pool (not in the inventory, not answering ping) and
the node with the most free RAM, as a ready inventory line.

## 4. The runner LXC

Add the line to `inventory/03-platform`:

```
[ci_runner]
runner1        ansible_host=192.168.1.41    proxmox_node=pve1  proxmox_vmid=140
```

then preview and create:

```
bin/kickstart runner1 --check
bin/kickstart runner1
```

`kickstart` runs three playbooks for that one host: `provision.yml`
(creates the LXC through the API, the deploy key goes into root's
`authorized_keys`), `bootstrap.yml` (deploy user, key, sudo, `/opt/stacks`)
and `base.yml` (packages, unattended security updates, Docker CE because
`ci_runner` is in `docker_hosts`). Run it again later and it only
compares the LXC with the inventory and re-applies bootstrap and base.

Keep the runner **off** the hosts that deploy stacks: recreating a stack on
the runner's own host can kill the job that is doing it.

### Register it with GitLab

1. GitLab: **Settings > CI/CD > Runners > New project runner** (or a group
   runner). Set the **tags** and "run untagged jobs" there. With an
   authentication token they are fixed at creation, and
   `gitlab-runner register` refuses them on the command line. Copy the
   `glrt-...` token, it is shown once.
2. Encrypt it into the inventory:

   ```
   openssl rand -base64 24 > .vault_pass.txt && chmod 600 .vault_pass.txt   # once
   cp inventory/group_vars/ci_runner/vault_gitlab_runner.yml.example \
      inventory/group_vars/ci_runner/vault_gitlab_runner.yml
   ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
      --name vault_gitlab_runner_token 'glrt-...'
   ```

   Paste the output over the placeholder line in `vault_gitlab_runner.yml`
   (it is gitignored, and `.vault_pass.txt` too). Back the vault password
   up somewhere safe: without it the value is gone.
3. Run the role:

   ```
   ansible-playbook playbooks/runner.yml --vault-password-file .vault_pass.txt --check
   ansible-playbook playbooks/runner.yml --vault-password-file .vault_pass.txt
   ```

   It adds GitLab's apt repo, installs `gitlab-runner`, puts its user in
   the `docker` group, registers with the docker executor (skipped if
   `/etc/gitlab-runner/config.toml` already holds the token), and sets
   `concurrent` from `gitlab_runner_concurrent`. The runner shows as online
   in the GitLab UI within a minute. Run a pipeline with a job whose tags
   match.

If `apt update` complains that GitLab's repo has no `trixie` suite, set
`gitlab_runner_apt_suite: bookworm` in `ci_runner/vars.yml`.

## 5. A registry for your images

The build pipeline (`build/`) pushes the images it builds somewhere, the
deploy repo pins them by that name, and the app hosts pull them from it.
Pick one. A registry host runs zot or Harbor, not both.

### Option A: GitLab's built-in registry (default, nothing to install)

If your GitLab has the container registry enabled (gitlab.com does, a
self-hosted one needs `registry_external_url`), do nothing. With no
registry variable set, the build job pushes to the project's own registry:

```
registry.gitlab.example.com/<group>/<project>/<image>:<tag>
```

logging in with the job's own credentials (`CI_REGISTRY_USER`,
`CI_REGISTRY_PASSWORD`). Point the `image:` lines in the deploy repo at
that path, and let the app hosts log in with a deploy token that has
`read_registry` (Settings > Repository > Deploy tokens) if the project is
private.

### Option B: zot (pull-through cache, own registry)

[zot](https://zotregistry.dev) is a small OCI registry. Run it on its own
LXC when you want a registry that is not tied to GitLab, or a local cache
so hosts and k3s nodes pull `docker.io` and `ghcr.io` images over the LAN
(and keep working when Docker Hub rate limits you). It is optional and
costs one more LXC.

1. Uncomment `registry1` in `inventory/02-services` (group
   `services_registry`), set a free address, and create it:

   ```
   bin/kickstart registry1
   ```
2. Create the push user. zot wants a bcrypt htpasswd line, which goes into
   vault like the runner token:

   ```
   cp inventory/group_vars/services_registry/vault_zot.yml.example \
      inventory/group_vars/services_registry/vault_zot.yml
   ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
      --name vault_zot_htpasswd "$(htpasswd -nbB build 'PASSWORD')"
   ```

   Paste the output over the placeholder (the file is gitignored).
3. Run the role (Docker, a config rendered from `roles/zot`, a systemd
   unit around the pinned image):

   ```
   ansible-playbook playbooks/registry.yml --vault-password-file .vault_pass.txt --check
   ansible-playbook playbooks/registry.yml --vault-password-file .vault_pass.txt
   ```

   Set `zot_image` to a current release first (see the role's defaults,
   the pinned version is unchecked).
4. TLS or not. With `zot_tls_cert` and `zot_tls_key` empty, zot serves
   **plain HTTP**. On a LAN you control that is the simple choice, but
   logins and images are then readable on the wire, and every client has
   to be told to accept it: `"insecure-registries": ["registry1:5000"]` in
   a Docker host's `/etc/docker/daemon.json`, an `http://` endpoint in k3s's
   `registries.yaml`, `TRIVY_INSECURE=true` for Trivy. Use certificates
   (`zot_tls_cert`, `zot_tls_key`) for anything beyond that LAN.

Use it in two ways, or both:

- **As the push registry.** In the build project's CI/CD variables set
  `REGISTRY_URL=registry1.example.com:5000`, `REGISTRY_PROJECT=build`,
  `REGISTRY_USER=build` and `REGISTRY_PASSWORD` (the password you hashed
  above). Images then are `registry1.example.com:5000/build/<image>:<tag>`,
  and the deploy repo's `image:` lines use that path.
- **As a pull-through cache.** The role's `sync` extension is configured
  as on-demand for `docker.io` and `ghcr.io`: the first pull of
  `registry1.example.com:5000/docker.io/library/alpine:3.20` fetches it from
  Docker Hub, later pulls come from zot's disk. Hosts can use the prefixed
  name directly in compose files and Dockerfiles. For k3s, mirror
  `docker.io` and `ghcr.io` to it so existing image names keep working:

  ```yaml
  # infra/roles/k3s/defaults/main.yml or a group_vars override
  k3s_registry_mirrors:
    docker.io:
      endpoint: ["http://192.168.1.65:5000"]
      rewrite: {"^(.*)$": "docker.io/$1"}
    ghcr.io:
      endpoint: ["http://192.168.1.65:5000"]
      rewrite: {"^(.*)$": "ghcr.io/$1"}
  ```

  Docker's own `registry-mirrors` does not fit this layout (it only
  covers Docker Hub and expects the images at the mirror's root), so the
  docker daemons on app hosts and in dind use the prefixed names instead.
  `infra/k3s/gitlab-runner.values.yaml.example` has the caveats for build pods.

If the k3s runner path (section 9) is in use, `k3s_embedded_registry: true`
additionally lets the nodes share pulled images with each other over the
cluster network (k3s's embedded registry mirror, built on Spegel). It is off
by default, needs port 5001 between the nodes, and complements zot rather
than replacing it: zot caches from the internet, this shares between nodes.

### Option C: Harbor (own registry with projects, robot accounts and Trivy)

[Harbor](https://goharbor.io) is a larger registry than zot. It has projects, robot accounts, a web UI and a built-in Trivy scan.
It is optional and an alternative to Option B. One registry host runs zot **or** Harbor, never both.
The old variables `HARBOR_URL`, `HARBOR_PROJECT`, `HARBOR_ROBOT_USER` and `HARBOR_ROBOT_TOKEN` still work as fallbacks.
`CVE_BACKEND=harbor` reads Harbor's own scan results.

| Resource | Value |
|---|---|
| RAM | about 4 GB (`lxc_memory: 4096`) |
| CPU cores | 2 |
| Disk | 40 GB at the minimum, 60 GB or more with the caches |
| LXC feature | `nesting=1` |

WARNING: Harbor runs about ten containers and needs the full RAM value. With less RAM the containers stop without a clear message.

CAUTION: Harbor needs internet access to Docker Hub and ghcr.io. The online installer pulls the images from there.

1. Uncomment `registry1` in `inventory/02-services` (group `services_registry`) and set a free address.
2. Open `inventory/group_vars/services_registry/vars.yml`. Set `registry_kind: harbor`. Set `lxc_memory: 4096`.
3. Create the LXC:

   ```
   bin/kickstart registry1
   ```
4. Create the vault file from the example. Encrypt the admin password and the database password:

   ```
   cp inventory/group_vars/services_registry/vault_harbor.yml.example \
      inventory/group_vars/services_registry/vault_harbor.yml
   ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
      --name vault_harbor_admin_password 'PASSWORD'
   ansible-vault encrypt_string --vault-password-file .vault_pass.txt \
      --name vault_harbor_db_password 'PASSWORD'
   ```

   Paste each output over the placeholder. The file is gitignored.
5. Set `harbor_hostname` to the DNS name that clients use. Do not use `localhost` or `127.0.0.1`.
6. Run the playbook:

   ```
   ansible-playbook playbooks/harbor.yml --vault-password-file .vault_pass.txt --check
   ansible-playbook playbooks/harbor.yml --vault-password-file .vault_pass.txt
   ```

   The role downloads the pinned installer and checks it with two checksums.
   It runs Harbor's own installer, starts Harbor with `harbor.service` and waits for `/api/v2.0/health`.
   Then it creates the proxy-cache projects `dockerhub` and `ghcr`, the push project `library` and the garbage collection schedule.
   Harbor makes `library` public on a new install. The role sets it to `harbor_push_project_public` (default private).
7. Optional: set `harbor_robot_create: true` and run the playbook again.
   The role creates the robot account `robot$build`. It writes the secret one time to `/opt/harbor/robot-build.secret` (mode 0600).
   The file has two lines: the login name, then the secret.
   Copy the user and the secret into the CI/CD variables. Then delete the file.
8. TLS or not. With `harbor_tls_cert` and `harbor_tls_key` empty, Harbor serves **plain HTTP** on port 80.
   On a LAN that you control, this is the simple choice. Logins and images are then readable on the wire.
   Each client must accept it: `"insecure-registries": ["registry1.example.com"]` in `/etc/docker/daemon.json` of a Docker host,
   an `http://` endpoint in the `registries.yaml` of k3s, and `TRIVY_INSECURE=true` for Trivy.
   Use certificates for anything beyond that LAN.

WARNING: The role refuses to upgrade a Harbor that already runs. A release can migrate the database, and you cannot undo this.
Read the [upgrade guide](https://goharbor.io/docs/main/administration/upgrade/) first. Back up `harbor_data_volume` and take a snapshot.
Then set `harbor_allow_upgrade: true` for one run.

**Build variables.** Set these CI/CD variables in the build project:

| Variable | Value |
|---|---|
| `REGISTRY_URL` | `registry1.example.com` (add `:port` if the port is not 80 or 443) |
| `REGISTRY_PROJECT` | `library` (the value of `harbor_push_project`) |
| `REGISTRY_USER` | `robot$build` |
| `REGISTRY_PASSWORD` | the robot secret |

The images are `registry1.example.com/library/<image>:<tag>`. The `image:` lines of the deploy repo use this path.

**Deploy hosts.** A docker host that pulls from a private project needs a login: `docker login registry1.example.com` with a robot account that has pull access.
For a plain HTTP Harbor, add the host to `insecure-registries` first. The proxy-cache projects are public for pulls by default.

**Pull-through cache.** The first pull of `registry1.example.com/dockerhub/library/alpine:3.20` fetches the image from Docker Hub.
Later pulls come from the disk of Harbor. For k3s, mirror both upstreams:

```yaml
k3s_registry_mirrors:
  docker.io:
    endpoint: ["http://192.168.1.65"]
    rewrite: {"^(.*)$": "dockerhub/$1"}
  ghcr.io:
    endpoint: ["http://192.168.1.65"]
    rewrite: {"^(.*)$": "ghcr/$1"}
```

Use `https://registry1.example.com` as the endpoint when TLS is on.

### CVE scanning

Two things check the images for known vulnerabilities, both with
[Trivy](https://trivy.dev):

- **At build time**, `trivy-check` runs right after the images are pushed
  and scans them straight from the registry. It is **report only** by
  default: findings show in the job log and as JSON artifacts, the pipeline
  still opens the deploy merge request. Set the CI/CD variable
  `TRIVY_FAIL_ON=CRITICAL` to make it fail instead, which stops the pipeline
  before the merge request. `TRIVY_SEVERITY` (default `HIGH,CRITICAL`) picks
  what is reported.
- **Daily**, `cve-scan` (schedule `SCHEDULE_TASK=cve-scan`) opens one GitLab
  issue per affected image and closes it when the image is clean. The default
  backend, `CVE_BACKEND=trivy`, lists the images the deploy repo has pinned
  and runs Trivy on each one from the registry, so it works with any
  registry above. `CVE_BACKEND=harbor` reads Harbor's own scan results over
  its API instead and needs Harbor. Both judge the pinned image, not the newest one.

Both run in a pinned `aquasec/trivy` image on the build runner and keep
Trivy's database in the CI cache. The daily job reads the deploy repo with a
separate read-only token (`DEPLOY_READ_TOKEN`). Details and the variable
table: [`build/README.md`](../build/README.md#cve-scanning).

## 6. App hosts

For a host or a stack that already runs, use `bin/adopt` and the [migration guide](migration.md).

Add them to `[services_apps]` in `inventory/02-services` and kickstart each:

```
bin/kickstart app1
bin/kickstart app2
```

They get the deploy user with sudo, `/opt/stacks` and Docker. `services_apps`
is also in `managed`, the group the deploy repo targets.

## 7. Point deploy at this inventory

In `deploy/ansible.cfg`:

```ini
[defaults]
inventory = ../infra/inventory, inventory/
```

and in deploy's `.gitlab/ci/base.yml`, clone infra before running Ansible with
the job token (infra must allow the deploy project under **Settings >
CI/CD > Job token permissions**):

```yaml
- |
  rm -rf "$CI_PROJECT_DIR/../infra"
  git clone --quiet --depth 1 --branch "${INFRA_REF:-main}" \
    "https://gitlab-ci-token:${CI_JOB_TOKEN}@${CI_SERVER_HOST}/<group>/infra.git" \
    "$CI_PROJECT_DIR/../infra"
```

Stack secrets stay in deploy, one file and one `!vault` value per key:
`inventory/group_vars/production/vault_<stack>.yml`, committed only as
`.yml.example`. Add the `PROXMOX_*` CI/CD variables (the same token, or a
second one with only `VM.Snapshot` and `VM.Audit`) so deploys snapshot
first. Details in [`infra/README.md`](../infra/README.md#how-deploy-reads-this-inventory).

## 8. Patching and the updates report

| | |
|---|---|
| Security updates | daily, automatic, by `unattended-upgrades` (set up by `base.yml`). Docker and containerd are excluded because a daemon restart restarts every container. |
| `ansible-playbook playbooks/patch.yml -e @.proxmox.json` | everything else, one host at a time: snapshot (`patch-*`, newest 2 kept), full-upgrade, reboot if needed, wait for containers and `patch_services` |
| `ansible-playbook playbooks/dist_upgrade.yml -e @.proxmox.json --limit <host>` | Debian 12 to 13, snapshot first (`dist-*`), skips hosts with `apt_holds` |
| `ansible-playbook playbooks/updates_report.yml` | read-only: pending updates, security count, reboot flag per host, into `host_updates.json` |
| `ansible-playbook playbooks/snapshot_report.yml -e @.proxmox.json` | read-only: all snapshots, who made them, which get pruned |
| `ansible-playbook playbooks/proxmox.yml --check --diff` | the Proxmox nodes themselves, as root: package repos, the optional subscription popup removal, NFS mounts for LXCs, and the k3s preparation (section 9) |

A guest that Proxmox cannot snapshot (a VM with passthrough disks, an LXC
on directory storage) needs `proxmox_snapshot_skip: true` in its host_vars.
`patch.yml`, `dist_upgrade.yml` and the deploy then skip the snapshot.
Make a backup of such a guest before you patch it.

CAUTION: `proxmox.yml` changes the apt repos on PVE 9 nodes. It turns on
`pve-no-subscription` and turns off the enterprise repos. If you have a
subscription, set `proxmox_host_no_subscription_repos: false` in
`inventory/group_vars/proxmox_nodes.yml` before the first run.

`.gitlab-ci.yml` runs `updates_report.yml` on a schedule (CI/CD > Schedules,
variable `SCHEDULE_TASK=check-host-updates`, for example `0 7 * * 1`) and
`scripts/host_updates_issue.py` keeps one issue up to date that closes
itself when everything is current. Set `SSH_PRIVATE_KEY` and
`GITLAB_API_TOKEN` as CI/CD variables for it. Patching itself stays a
manual run, on purpose.

Always `--check --diff` first, and run it with `--limit <host>` the first time.

## 9. Optional: a k3s runner cluster (heavier)

Only worth it if you want Kubernetes anyway. It needs three privileged
LXCs, host kernel changes on every Proxmox node, a pinned k3s version and
Helm. One runner LXC (section 4) is simpler and enough for most homelabs.

1. Uncomment `k3s1` to `k3s3` in `inventory/03-platform` (one per node, so
   the etcd quorum survives one node down; 2 cores and 8 GB each by default).
2. Prepare the hypervisors once (modules `overlay`, `br_netfilter`, sysctls).
   This also sets the package repos, see the CAUTION in section 8:

   ```
   ansible-playbook playbooks/proxmox.yml --check --diff
   ansible-playbook playbooks/proxmox.yml
   ```
3. Create the nodes. `lxc_unprivileged: false` and the raw `lxc.*` lines
   come from `group_vars/platform_k3s/lxc.yml`; the Proxmox API cannot set
   the raw lines, so `provision.yml` writes them into
   `/etc/pve/nodes/<node>/lxc/<vmid>.conf` over SSH as root on the node
   before the first start:

   ```
   bin/kickstart k3s1 && bin/kickstart k3s2 && bin/kickstart k3s3
   ```
4. The join token, from vault (see `vault_k3s.yml.example`), then install:

   ```
   ansible-playbook playbooks/k3s.yml --vault-password-file .vault_pass.txt --check
   ansible-playbook playbooks/k3s.yml --vault-password-file .vault_pass.txt
   ```

   One node at a time. The first node in `[platform_k3s]` starts the
   cluster (`cluster-init`), the others join through it; set
   `k3s_version` in `roles/k3s/defaults/main.yml` to a current release first.
5. The runner, on a k3s server (`sudo k3s kubectl ...`) or from your
   workstation with the copied `/etc/rancher/k3s/k3s.yaml`:

   ```
   cp k3s/gitlab-runner.values.yaml.example k3s/gitlab-runner.values.yaml
   $EDITOR k3s/gitlab-runner.values.yaml          # gitlabUrl
   kubectl create namespace gitlab-runner
   kubectl -n gitlab-runner create secret generic runner-docker \
     --from-literal=runner-token='glrt-...' --from-literal=runner-registration-token=''
   helm repo add gitlab https://charts.gitlab.io
   helm upgrade --install gitlab-runner gitlab/gitlab-runner \
     -n gitlab-runner -f k3s/gitlab-runner.values.yaml
   ```

   The token is created in the GitLab UI like in section 4 and lives only in
   the Kubernetes Secret, never in the values file. Jobs then run as pods
   (Kubernetes executor). Check the values against your chart version with
   `helm show values gitlab/gitlab-runner`.

If you rebuild the first k3s node from scratch, move another node to the
top of the group first, or it would start a new cluster instead of rejoining.

## 10. Troubleshooting

| Symptom | Look at |
|---|---|
| `bin/kickstart` says `.proxmox.json` is missing | step 1; run it from the `infra/` directory |
| `403` or `Permission check failed` from the API | `pveum acl list`, the token needs the role on `/` (or your pool, storage and bridge); privilege separation means the token and its user both need the ACL |
| `proxmox_lxc` assertion about `deploy_public_key` | replace the placeholder in `inventory/group_vars/all.yml` |
| LXC creation fails on the template | `pveam list local` and `lxc_template`; the storage must hold CT templates |
| "address must be free" | the IP answers ping; pick one from `bin/kickstart --free` |
| `Permission denied (publickey)` after create | `ssh-add -l` shows the key whose public half is `deploy_public_key`; the container was created with that key |
| Snapshot step fails | storage that cannot snapshot (directory storage); use LVM-thin, ZFS or btrfs |
| Runner offline, jobs stuck | `systemctl status gitlab-runner` and `journalctl -u gitlab-runner` on the LXC; tags in the job must match the runner's |
| Build job cannot log in or push | `REGISTRY_*` (or the old `HARBOR_*`) are set per the table in `build/README.md`; with none set the job uses the project's own registry, which must be enabled for it |
| `http: server gave HTTP response to HTTPS client` | the registry is plain HTTP: `insecure-registries` in Docker, an `http://` endpoint in k3s, `TRIVY_INSECURE=true` for Trivy |
| Docker builds in jobs fail | `gitlab_runner_docker_privileged` is false by default; docker-in-docker needs it (only for runners of your own, protected projects) |
| `ansible.cfg` ignored in CI | the checkout is world-writable; set `ANSIBLE_CONFIG` explicitly and `chmod go-w "$CI_PROJECT_DIR"` |
| Hosts missing from `base.yml` | they are not in `[base]` (see `99-organisational_groups`) |

> **Lessons**
>
> - **Tailscale accept-routes on subnet routers.** Leave it off on every
>   router. A standby router that accepts the primary's LAN route installs
>   it in routing table 52, which beats the main table, and then answers LAN
>   clients through `tailscale0`: SSH and CI to it time out while everything
>   looks up. `group_vars/edge_vpn.yml` sets it false and `roles/tailscale`
>   enforces it.
> - **Read every byte before a dist-upgrade.** Run `--check --diff`, read
>   the whole package list and every config file it would replace, and do
>   hosts one at a time. A snapshot is a rollback, not a review. The
>   playbook keeps your config files (`confold`) and stops at the first
>   failure, but only you know which package you cannot lose.
> - **Docker restarts are outages.** Daemon upgrades restart every
>   container, so they are excluded from automatic updates and happen in
>   `patch.yml` after a snapshot, or are held with `apt_holds`.
> - **Do not run the runner where it deploys.** A job that recreates its own
>   host's containers can kill itself mid-run.
