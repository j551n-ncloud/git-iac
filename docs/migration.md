# Move a running homelab into this repo

You do not build a second system next to your lab. The repo takes over what runs, one host and one stack at a time.
You can stop after each step, and the lab still works. [ADR 0009](adr/0009-adopt-step-by-step.md) gives the reasons.

`infra/bin/adopt` does the work that is the same for each host and stack:

| Command | Function |
|---|---|
| `bin/adopt` | Asks for the address of a host, then for its stack folders |
| `bin/adopt host <ip>` | Finds the guest in Proxmox, adds its inventory line and sets up the deploy user |
| `bin/adopt stack <host>` | Lists the Compose projects on the host |
| `bin/adopt stack <host> <folder>` | Copies one stack into `deploy/` and encrypts the values of its `.env` |

`--check` shows the changes and writes nothing.
`adopt` does not restart a container and does not deploy. You review the changes in git.

| Term | Meaning |
|---|---|
| Guest | An LXC or a VM in Proxmox |
| Stack | One Compose project: a folder with a compose file |
| Vault | Ansible Vault. It encrypts secrets, so that they can be in git |

## Before you start

1. Do steps 0 to 2 of the [tutorial](proxmox-tutorial.md). You need the API token, your deploy key and your network values.
2. Remove the sample hosts from the inventory of `infra` and `deploy`.
3. Create the vault password one time, in `deploy/`:

   ```bash
   (umask 077; openssl rand -base64 24 > .vault_pass.txt)
   ```

4. Store a copy of the vault password in a password manager. Without it, you cannot read the encrypted values.
5. Start with a stack that is not important.

## 1. Adopt a host

Run the commands in `infra/`.

1. Look at the result first: `bin/adopt host 192.168.1.50 --check`
2. Adopt the host: `bin/adopt host 192.168.1.50`
3. Enter the root password one time, when `ssh` asks for it. `adopt` does not see the password and does not store it.
4. Commit the new inventory line.

The host then has a `deploy` user with your key and with sudo. Docker and the containers stay as they are.

| Condition | Solution |
|---|---|
| Debian refuses the root password | This is the default of Debian. Use an account with sudo: `--user <name>`. For an LXC, `adopt` also shows a `pct exec` command for the Proxmox node |
| Proxmox does not know the address of a VM | Install the guest agent, or use `--vmid <number>` |
| The address comes from DHCP | Make a reservation in the DHCP server. The inventory needs an address that does not change |
| The host is not in Proxmox | `adopt` cannot find it. Add the inventory line by hand and run `playbooks/bootstrap.yml` |

NOTE: The preflight of `deploy` fails for a host in the group `managed` without stacks.
Adopt the first stack of the host before the next pipeline of `deploy` runs.

`bin/kickstart <host>` is optional after this. It installs the base packages and the automatic security updates.

### VMs

The sample group `services_apps` is for LXCs. Add a group for VMs one time:

1. Add the empty group `[services_vms]` to `inventory/02-services`.
2. Add the line `services_vms` below `[services:children]` in the same file.
3. Add the line `services_vms` below `[managed:children]`, `[base:children]`, `[docker_hosts:children]` and `[vms:children]`
   in `inventory/99-organisational_groups`.
4. Adopt the VM: `bin/adopt host 192.168.1.60 --group services_vms`

## 2. Adopt a stack

1. List the stacks: `bin/adopt stack <host>`
2. On the host, run `docker compose up -d --dry-run` in the stack folder. Make sure that it changes nothing.
3. Look at the result: `bin/adopt stack <host> /srv/immich --check`
4. Adopt the stack: `bin/adopt stack <host> /srv/immich`
5. Read the warnings.

WARNING: `adopt` encrypts the values in `.env` only. A password in the compose file itself stays readable.
`adopt` warns about the passwords that it recognizes, but it cannot find all of them.
Move them to `.env` on the host, and read the compose file before you commit it.

`adopt` writes these files:

| File in `deploy/` | Content |
|---|---|
| `compose/<stack>/docker-compose.yml` | The compose file, without changes |
| `compose/<stack>/env.j2` | The keys of `.env`, without the values and comments |
| `inventory/group_vars/<environment>/vault_<stack>.yml` | The encrypted values |
| `inventory/host_vars/<host>.yml` | A new entry in `stacks`, with the present folder in `path` |

`adopt` then compares the values with the `.env` on the host and runs the preflight of `deploy`.
If a check fails, it removes its files again.

`adopt` stops when a deploy could damage the stack:

- The project has a different name than the folder gives. A deploy would start with empty volumes.
- The stack uses more than one compose file.
- A container of the project is not in the compose file. A deploy would remove it.

Other files in the folder, for example a `Caddyfile`, stay on the host only.
To manage one with git, copy it to `compose/<stack>/` and add it to `extra_files` of the stack.

## 3. The first deploy

CAUTION: The first deploy usually recreates the containers of the stack one time. This is a short downtime.
The volumes and folders with data stay. `adopt` tells you if this occurs.

CAUTION: In production, a deploy also removes all Docker images on the host that no container uses.
Set `docker_compose_prune: false` in the `host_vars` of the host to keep them.

1. Make a backup or a Proxmox snapshot of the host.
2. Commit the files. A merge to `main` deploys the stack, if your pipeline is set up.
3. Without a pipeline, deploy from your workstation, in `deploy/`:

   ```bash
   ansible-playbook -i ../infra/inventory -i inventory playbooks/deploy.yml \
     --limit <host> -e stack_filter=<stack> --vault-password-file .vault_pass.txt
   ```

4. Open the service and check it.
5. If the old file had a different name, for example `compose.yaml`, delete it on the host. `docker-compose.yml` replaces it.

NOTE: This public copy ignores `vault_*.yml` in git. A pipeline needs these files.
In your private repo, add them with `git add -f`, or remove the lines from `.gitignore`.

## Go back

Before the commit, delete the new files and restore the changed ones with `git restore`.
After a deploy, the stack is still a normal Compose project in its old folder.
Remove its entry from `stacks` to stop the management. The containers continue to run.
If it was the last stack of the host, also move the host to a group that is not in `managed`.
