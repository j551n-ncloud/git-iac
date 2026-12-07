# netboot

Installs Proxmox VE nodes over the network, with no USB stick. The netboot
server is a small Debian LXC (`netboot1`, 192.168.1.30 in this sample). It
needs about 10 GB of disk. Hosts can come from `../infra/inventory` (see
`ansible.cfg`), or you give the host its address in `inventory/hosts.yml`.

Most consumer routers cannot send PXE boot information, and you do not want
a second DHCP server in the LAN. This role works next to the router's DHCP.

## How it works

dnsmasq on the netboot server runs as **proxy-DHCP** (a DHCP server that only adds boot
information and never hands out addresses). The router gives the address,
dnsmasq gives the boot file.

```mermaid
sequenceDiagram
    participant N as New node (PXE firmware)
    participant R as Router (DHCP)
    participant D as netboot1 dnsmasq
    participant W as netboot1 nginx :8080

    N->>R: DHCP request (PXEClient)
    R-->>N: address, gateway, DNS
    D-->>N: boot file snponly.efi or undionly.kpxe
    N->>D: TFTP: iPXE
    D-->>N: iPXE asks again, gets boot.ipxe
    N->>W: boot.ipxe (public)
    Note over N: key within 10 s, then login
    N->>W: menu.ipxe (login)
    Note over N: pick the node, press y
    N->>W: install/<node>.ipxe (login, only while published)
    N->>W: kernel and initrd
    N->>W: proxmox.iso, 1.7 GB, into RAM
    N->>W: POST for answer.toml (only while published)
    Note over N: unattended install, reboot
```

## Safety

Every network boot starts with `boot.ipxe`, the only public script. It
waits 10 seconds for a key. Without a key, the machine boots from its local
disk, so a server with network boot first in its boot order never hangs.
After a key, it asks for the login, with 3 tries. Ctrl-C or 3 wrong logins
also boot from the local disk.

An install needs all of these:

| Guard | Where |
|---|---|
| Menu login (in your password manager and the vault) | `boot.ipxe`, nginx basic auth on `/pve/menu.ipxe` and `/pve/install/` |
| Answer file and install entry published for exactly one node | `playbooks/pve_install.yml` publishes, waits, and removes them again |
| `y` within 15 seconds | `install.ipxe` |

The default menu entry is "Boot from local disk", after 15 seconds.

CAUTION: The installer erases the target disk without a question. Publish
only the node that is in front of you.

## Terms

| Term | Meaning |
|---|---|
| answer file | `answer.toml`, the answers to every installer question |
| prepared ISO | the official ISO, changed by `proxmox-auto-install-assistant` to fetch its answer from `http://192.168.1.30:8080/pve/answer.toml` |
| netboot initrd | the initrd of the ISO, plus NIC drivers and a hook that downloads the ISO into RAM |

## Install a node

1. Add the node to `netboot_pve_nodes` in `inventory/host_vars/netboot1/main.yml` (name, CIDR, label).
2. Run `ansible-playbook playbooks/netboot.yml`. This adds the menu entry.
3. On the target, switch off Secure Boot. Set the SATA controller to AHCI.
4. Disconnect all disks that must not be erased.
5. Run `ansible-playbook playbooks/pve_install.yml -e node=<name>`. The playbook waits.
6. Boot the target from the network. Press a key within 10 seconds.
7. Log in with the menu login: type the user, press the Down arrow, type the password, press Ctrl-X.
8. Select the node in the menu.
9. Press `y`. On a German keyboard, press the key labeled Z (iPXE uses a US layout).
10. Wait until the playbook reports that the installer has its answer. The playbook then removes the answer file.
11. Add the node to the infra repo `inventory/05-proxmox`. Run infra's `playbooks/proxmox.yml`.
12. On the node, run `apt update && apt full-upgrade`.
13. On the node, run `pvecm add <IP of a cluster node>`. Do this while the node has no guests.

The menu login is in the vault (`vault_netboot_user`,
`vault_netboot_password`, see `inventory/host_vars/netboot1/vault.yml.example`).
Use lowercase letters and digits only, without y and z: iPXE uses a US
keyboard layout. After a change, run `playbooks/netboot.yml`.

## Change the Proxmox version

1. Get the new checksum from https://enterprise.proxmox.com/iso/SHA256SUMS.
2. Change `netboot_pve_iso_version` and `netboot_pve_iso_sha256` in `roles/netboot/defaults/main.yml`.
3. Run `ansible-playbook playbooks/netboot.yml`.
4. Install a test VM (`pve-test`) before you install a real node.

The netboot server has room for one ISO version only. The playbook deletes the old
version before it downloads the new one. If the build fails, no version is
usable until the next successful run.

## Add a NIC driver

Add the kernel module name to `netboot_nic_modules`. The build takes the
module and its dependencies from the ISO. Then run `playbooks/netboot.yml`.
The initrd is rebuilt when the module list changes.

## Test VM

Test every new ISO version in a VM before a real node. In the private
original, the first test (2026-12-06) installed PVE 9.3-1 twice, in a few
minutes each.

1. Create a VM like your real node, for example: machine q35, BIOS OVMF with EFI disk, pre-enrolled keys off, one SATA disk of 32 GB or more, virtio NIC on vmbr0, 6 GB RAM.
2. Add a VirtIO RNG device (`rng0: source=/dev/urandom`). Without it, OVMF does not start its network stack and sends no PXE request.
3. Add `{ name: pve-test, cidr: 192.168.1.198/24, label: test VM }` to `netboot_pve_nodes`. Run `playbooks/netboot.yml`.
4. Install `pve-test` as in "Install a node", steps 5 to 10.
5. Check the result: `ssh root@192.168.1.198 pveversion` works with the SSH key from the answer file.
6. Delete the VM. Remove `pve-test` from `netboot_pve_nodes` and run `playbooks/netboot.yml`.

After an install, the UEFI boot entry `proxmox` boots first. To boot from
the network again, open the boot menu of OVMF (Esc at start) and select
`UEFI PXEv4`.

## Files

| Path | What |
|---|---|
| `roles/netboot/tasks/main.yml` | packages, dnsmasq, nginx, iPXE binaries, memtest86+, start script and menu |
| `roles/netboot/templates/boot.ipxe.j2` | public start script: 10 s key prompt, login, colours |
| `roles/netboot/templates/menu.ipxe.j2` | the menu (netboot.xyz layout), behind the login |
| `roles/netboot/tasks/iso.yml` | ISO download, prepare, initrd build |
| `roles/netboot/tasks/publish.yml` | publish, wait, unpublish (for `pve_install.yml`) |
| `roles/netboot/files/build-initrd.sh` | builds the netboot initrd on the netboot server |
| `inventory/host_vars/netboot1/` | nodes, root SSH keys, vault (menu login, root password hash) |
