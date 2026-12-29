<a id="readme-top"></a>

[![Forks][forks-shield]][forks-url]
[![Stars][stars-shield]][stars-url]
[![Issues][issues-shield]][issues-url]
[![MIT License][license-shield]][license-url]

<div align="center">
  <h1>git-iac</h1>
  <p>
    A homelab on Proxmox, run from git with Ansible and Docker Compose.
    <br />
    <a href="docs/wiki/README.md"><strong>Read the docs</strong></a>
    <br />
    <br />
    <a href="docs/proxmox-tutorial.md">Tutorial</a>
    &middot;
    <a href="https://github.com/j551n-ncloud/git-iac/issues/new?labels=bug">Report a bug</a>
    &middot;
    <a href="https://github.com/j551n-ncloud/git-iac/issues/new?labels=enhancement">Request a feature</a>
  </p>
</div>

<details>
  <summary>Table of contents</summary>
  <ol>
    <li><a href="#about-the-project">About the project</a>
      <ul>
        <li><a href="#how-it-works">How it works</a></li>
        <li><a href="#built-with">Built with</a></li>
      </ul>
    </li>
    <li><a href="#getting-started">Getting started</a>
      <ul>
        <li><a href="#prerequisites">Prerequisites</a></li>
        <li><a href="#installation">Installation</a></li>
      </ul>
    </li>
    <li><a href="#usage">Usage</a></li>
    <li><a href="#documentation">Documentation</a></li>
    <li><a href="#roadmap">Roadmap</a></li>
    <li><a href="#contributing">Contributing</a></li>
    <li><a href="#license">License</a></li>
    <li><a href="#contact">Contact</a></li>
    <li><a href="#acknowledgments">Acknowledgments</a></li>
  </ol>
</details>

## About the project

- **One inventory line** creates and patches a host.
- **One compose file** is one service.
- **One merge** takes a snapshot of the target and deploys only the changed stacks.

This is a sanitized copy of a production setup with 3 Proxmox nodes, about 25 LXCs and a few VMs.
Names and addresses are examples, and the repo contains no secrets.
See [What is verified](docs/wiki/verified.md) for the tested parts.

### How it works

| Part | What it does |
|---|---|
| [**infra**](infra) | Creates, updates and backs up the hosts |
| [**deploy**](deploy) | Runs the Docker Compose stacks on the hosts |
| [**build**](build) | Builds your own images and opens merge requests for `deploy` |
| [**netboot**](netboot) | Optional: installs new Proxmox VE nodes over the network (proxy-DHCP, iPXE menu with login, unattended install) |

```mermaid
flowchart LR
  subgraph infra["infra/"]
    inv["inventory<br/>one line per host"]
    ks["bin/kickstart<br/>doctor, create LXC or VM,<br/>bootstrap, base"]
    enc["tang.yml + luks.yml<br/>encrypted data disks"]
    life["patch.yml, dist_upgrade.yml<br/>snapshot first"]
    px["proxmox.yml + nfs.yml<br/>node repos, NFS for LXCs"]
  end
  nb["netboot/ (optional)<br/>PXE install of<br/>new Proxmox nodes"] -.->|installs| node["Proxmox node"]
  px --> node
  node -->|runs| host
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

<p align="right">(<a href="#readme-top">back to top</a>)</p>

### Built with

[![Proxmox][proxmox-shield]][proxmox-url]
[![Ansible][ansible-shield]][ansible-url]
[![Docker][docker-shield]][docker-url]
[![GitLab CI][gitlab-shield]][gitlab-url]
[![Debian][debian-shield]][debian-url]

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Getting started

This is the short version. The [tutorial](docs/proxmox-tutorial.md) has the full procedure.

### Prerequisites

- Proxmox VE 8 or 9 with storage that supports snapshots, and a Debian 13 LXC template
- A static address range that the DHCP server does not use
- GitLab (gitlab.com or self-hosted) and one runner on your LAN
- A workstation with Python 3, `ansible-core`, `git` and `ssh`

### Installation

1. Clone the repo:

   ```bash
   git clone https://github.com/j551n-ncloud/git-iac.git
   cd git-iac
   ```

2. Set your network, nodes and deploy key. Change the files in step 2 of the [tutorial](docs/proxmox-tutorial.md).
3. Do the steps in this example. Run them from the root of the repo. Each part has its own `ansible.cfg`, so Ansible runs inside its folder:

```bash
# 1. a minimal API token (run on a Proxmox node, as root)
ssh root@<node> 'bash -s' < infra/scripts/proxmox-api-token.sh > infra/.proxmox.json

# 2. your network, storage and nodes
$EDITOR infra/inventory/group_vars/all.yml infra/inventory/05-proxmox

# 3. a host is one line; kickstart suggests a free vmid, IP and node
infra/bin/kickstart --free
infra/bin/kickstart <host> --check     # dry run, then without --check

# 4. the runner. Set its token first, see step 4 of the tutorial
(cd infra && ansible-playbook playbooks/runner.yml --limit <runner> --vault-password-file .vault_pass.txt)

# 5. a stack from deploy/inventory/host_vars/<host>.yml, see "Usage"
(cd deploy && ansible-galaxy collection install -r requirements.yml)
(cd deploy && ansible-playbook -i ../infra/inventory -i inventory playbooks/deploy.yml --limit <host> -e stack_filter=<name>)

# 6. optional: a new Proxmox node over the network (see netboot/README.md)
(cd netboot && ansible-playbook playbooks/pve_install.yml -e node=<name>)
```

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Usage

To take over a host or a stack that already runs, use `infra/bin/adopt`. See the [migration guide](docs/migration.md).

To add a service to a host:

1. Put its compose file in `deploy/compose/myapp/docker-compose.yml`.
2. Add the service to `deploy/inventory/host_vars/<host>.yml`:

   ```yaml
   stacks:
     - name: myapp
       compose_src: compose/myapp
   ```

3. Merge the change. The pipeline deploys it.

[`deploy/compose/miniflux`](deploy/compose/miniflux) is an example with a database and a backup.
See the [reference](docs/wiki/reference.md) for more examples and all settings.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Documentation

| Page | Content |
|---|---|
| [Tutorial](docs/proxmox-tutorial.md) | The full setup procedure |
| [Migration](docs/migration.md) | Move running hosts and stacks into the repo |
| [Design decisions](docs/wiki/design-decisions.md) | Core concepts, reasons, trade-offs and history |
| [Reference](docs/wiki/reference.md) | Files, schedule, extensions and registry settings |
| [Backups](docs/wiki/backups.md) | Install, check and restore backups |
| [What is verified](docs/wiki/verified.md) | The tested parts |
| [Decision records](docs/adr) | ADR 0001 to 0010: backups, no setup wizard, Compose, deploys, CI limits, updates, image tags, GitLab, step by step adoption, the adopt command |

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Roadmap

- [x] File backups with restic
- [x] Compose example with a database
- [x] Keep staging out of production runs (`managed:!staging` in the deploy jobs)
- [ ] The doctor for VMs (it checks only LXCs)
- [x] Proxmox VE install over the network (`netboot/`)
- [x] NFS exports and NFS mounts for unprivileged LXCs
- [x] Tests for the restic backup in CI (render, unit, end to end, shellcheck)
- [x] Move LUKS disks to a new Tang server, with a test in CI
- [x] Proxmox Backup Server role
- [ ] More tests in the pipelines ([#8](https://github.com/j551n-ncloud/git-iac/issues/8))

See the [open issues](https://github.com/j551n-ncloud/git-iac/issues) for the full list.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Contributing

1. Fork the repo.
2. Create a branch: `git checkout -b my-change`
3. Commit your change.
4. Push the branch: `git push origin my-change`
5. Open a pull request.

WARNING: Do not include passwords, keys or tokens in a change.

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## License

This project uses the MIT License. See [LICENSE](LICENSE).

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Contact

- GitHub: [@j551n-ncloud](https://github.com/j551n-ncloud)
- Questions: [open an issue](https://github.com/j551n-ncloud/git-iac/issues/new)

<p align="right">(<a href="#readme-top">back to top</a>)</p>

## Acknowledgments

- [Best-README-Template](https://github.com/othneildrew/Best-README-Template)
- [Proxmox-GitOps](https://github.com/stevius10/Proxmox-GitOps)
- [community-scripts/ProxmoxVE](https://github.com/community-scripts/ProxmoxVE), source of the subscription popup removal in `infra/roles/proxmox_host`
- [urbex](https://github.com/urbforge/urbex)

<p align="right">(<a href="#readme-top">back to top</a>)</p>

[forks-shield]: https://img.shields.io/github/forks/j551n-ncloud/git-iac.svg?style=for-the-badge
[forks-url]: https://github.com/j551n-ncloud/git-iac/forks
[stars-shield]: https://img.shields.io/github/stars/j551n-ncloud/git-iac.svg?style=for-the-badge
[stars-url]: https://github.com/j551n-ncloud/git-iac/stargazers
[issues-shield]: https://img.shields.io/github/issues/j551n-ncloud/git-iac.svg?style=for-the-badge
[issues-url]: https://github.com/j551n-ncloud/git-iac/issues
[license-shield]: https://img.shields.io/github/license/j551n-ncloud/git-iac.svg?style=for-the-badge
[license-url]: LICENSE
[proxmox-shield]: https://img.shields.io/badge/Proxmox-E57000?style=for-the-badge&logo=proxmox&logoColor=white
[proxmox-url]: https://www.proxmox.com/
[ansible-shield]: https://img.shields.io/badge/Ansible-000000?style=for-the-badge&logo=ansible&logoColor=white
[ansible-url]: https://docs.ansible.com/
[docker-shield]: https://img.shields.io/badge/Docker-2496ED?style=for-the-badge&logo=docker&logoColor=white
[docker-url]: https://www.docker.com/
[gitlab-shield]: https://img.shields.io/badge/GitLab_CI-FC6D26?style=for-the-badge&logo=gitlab&logoColor=white
[gitlab-url]: https://docs.gitlab.com/ci/
[debian-shield]: https://img.shields.io/badge/Debian_13-A81D33?style=for-the-badge&logo=debian&logoColor=white
[debian-url]: https://www.debian.org/
