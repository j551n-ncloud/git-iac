# Inventory structure

Ansible reads the `##-name` files in order:

| File | Content |
|---|---|
| `01-` to `98-` | Hosts. Each host is in the list one time, in its functional group, with its address |
| `99-organisational_groups` | Only groups that contain other groups (`:children`). No hosts and no host settings |

Group names have levels: `<area>_<role>`. `<area>:children` collects them.
All addresses and names are examples (`192.168.1.x`, `pve1`, `app1`). Replace them with your values.

## Where to put a setting

| Setting | Place |
|---|---|
| Short facts of one host (`ansible_host`, `proxmox_node`, `proxmox_vmid`) | The host line in `01-` to `98-` |
| Settings of a group | `group_vars/<group>.yml`. Example: `edge_vpn.yml` has the Tailscale settings and `patch_services` |
| Default LXC sizes (`lxc_*`) | `group_vars/all.yml` |
| LXC sizes of a group | The `group_vars` of the group. Example: `edge.yml` has 1 core and 512 MB |
| LXC sizes of one host that are different | The host line, for example `lxc_memory=6144 lxc_disk_gb=40` |
| Lists and long notes of one host | `host_vars/<host>.yml`. `host_vars/HOSTNAME.yml.example` shows the keys |
| Secrets | Files with one `!vault` value per key, next to their group |

`provision.yml --check` lists each LXC that is different from the inventory.

Use one file per secret, for example `group_vars/ci_runner/vault_gitlab_runner.yml`.
This repo has only the `.yml.example` files. Git ignores the real files.

## Rules

- Keep a host that is off in its group. Comment it out, and add the reason and the date.
- Ansible does not touch a host that is commented out. Remove the comment sign to bring it back.
- Make sure that a playbook, a role or a vars file uses each group. Remove the other groups.
- `05-proxmox` lists the hypervisors (`proxmox_nodes`, root). Playbooks for guests exclude them (`all:!proxmox_nodes`).
- The deploy repo reads this inventory and adds its stack variables. It uses the groups `managed`, `production` and `staging`.
