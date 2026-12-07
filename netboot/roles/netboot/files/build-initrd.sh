#!/bin/sh
# Builds the netboot initrd for the Proxmox installer (managed by
# netboot, roles/netboot).
#
# The installer looks for /proxmox.iso inside its initrd. Appending the
# 1.7 GB ISO makes a 2 GB initrd that UEFI firmware refuses to load. So
# this keeps the ISO's own small initrd and adds:
#   - NIC drivers (plus dependencies) from the ISO's installer squashfs
#   - a udhcpc script that applies the lease
#   - a hook in init that downloads the ISO from proxmox-iso-url=
#
# The original initrd stays unchanged. The changes go into a second cpio
# archive appended to it; the kernel unpacks both, later files win. This
# also works in an unprivileged LXC, which can't create the device nodes
# that unpacking and repacking the whole initrd would need.
#
# Usage: build-initrd.sh <prepared ISO> <out dir> <hook> <udhcpc script> <module>...
# Writes <out dir>/linux26, <out dir>/initrd and <out dir>/SHA256SUMS.
set -eu

iso=$1 out=$2 hook=$3 udhcpc=$4
shift 4

work=$(mktemp -d "$out/.build.XXXXXX")
trap 'rm -rf "$work"' EXIT
cd "$work"

echo "extracting kernel, initrd and installer squashfs"
osirrox -indev "$iso" \
  -extract /boot/linux26 linux26 \
  -extract /boot/initrd.img initrd.img \
  -extract /pve-installer.squashfs installer.squashfs >/dev/null 2>&1

# only init and the module tree, no device nodes
mkdir root
zstd -dcq initrd.img | (cd root && cpio -id --quiet 'init' 'lib/modules/*')

kver=$(ls root/lib/modules)
if [ "$(echo "$kver" | wc -w)" -ne 1 ]; then
  echo "expected one kernel in the initrd, found: $kver" >&2
  exit 1
fi
echo "kernel $kver"

# modules.dep of the full module tree, to resolve dependencies. The
# squashfs uses merged /usr (usr/lib/modules), the initrd a real lib/.
sqmod="usr/lib/modules/$kver"
unsquashfs -q -n -no-xattrs -d sq installer.squashfs "$sqmod/modules.dep" "$sqmod/modules.builtin" >/dev/null
if [ ! -f "sq/$sqmod/modules.dep" ]; then
  sqmod="lib/modules/$kver"
  unsquashfs -q -n -no-xattrs -f -d sq installer.squashfs "$sqmod/modules.dep" "$sqmod/modules.builtin" >/dev/null
fi
[ -f "sq/$sqmod/modules.dep" ] || { echo "no modules.dep for $kver in the installer squashfs" >&2; exit 1; }

# modules.dep lists every module with all its dependencies (transitive):
#   kernel/drivers/net/ethernet/broadcom/tg3.ko.zst: kernel/drivers/net/phy/libphy.ko.zst ...
dep="sq/$sqmod/modules.dep"
paths=""
for m in "$@"; do
  line=$(awk -v m="$m" -F: '{ n = $1; sub(/.*\//, "", n); sub(/\.ko(\.(zst|xz|gz))?$/, "", n);
         gsub("-", "_", n); mm = m; gsub("-", "_", mm); if (n == mm) { print; exit } }' "$dep")
  if [ -z "$line" ]; then
    if grep -Eq "/${m}\.ko$" "sq/$sqmod/modules.builtin"; then
      echo "module $m: built into the kernel"
      continue
    fi
    echo "module $m not found in $kver" >&2
    exit 1
  fi
  # paths relative to the kernel's module directory
  for rel in $(echo "$line" | tr -d ':'); do
    d="lib/modules/$kver/$rel"
    [ -e "root/$d" ] || [ -e "root/${d%.zst}" ] || [ -e "root/${d%.xz}" ] || paths="$paths $rel"
  done
done

# overlay: everything that goes into the appended archive
mkdir overlay
added=0
for rel in $(echo "$paths" | tr ' ' '\n' | sort -u); do
  src="$sqmod/$rel"
  unsquashfs -q -n -no-xattrs -f -d sq installer.squashfs "$src" >/dev/null
  dst=lib/modules/$kver/${rel%.zst}
  dst=${dst%.xz}
  mkdir -p "root/$(dirname "$dst")" "overlay/$(dirname "$dst")"
  case "$rel" in
    *.ko.zst) zstd -dcq "sq/$src" > "root/$dst" ;;
    *.ko.xz) xz -dc "sq/$src" > "root/$dst" ;;
    *) cp "sq/$src" "root/$dst" ;;
  esac
  cp "root/$dst" "overlay/$dst"
  echo "added $(basename "$dst")"
  added=$((added + 1))
done
echo "$added module files added"
depmod -b root "$kver"
mkdir -p "overlay/lib/modules/$kver"
cp root/lib/modules/"$kver"/modules.* "overlay/lib/modules/$kver/"

mkdir -p overlay/usr/share/udhcpc
install -m 0755 "$udhcpc" overlay/usr/share/udhcpc/default.script

# The hook goes right before the installer looks for /proxmox.iso. If a new
# ISO changed that line, stop instead of building an initrd that can't work.
marker='initrdisoimage="/proxmox.iso"'
if ! grep -q "$marker" root/init; then
  echo "marker '$marker' not found in init, the ISO's init changed" >&2
  exit 1
fi
awk -v hook="$hook" -v marker="$marker" '
  index($0, marker) && !done { while ((getline line < hook) > 0) print line; done = 1 }
  { print }
' root/init > overlay/init
chmod 0755 overlay/init

echo "appending overlay to the original initrd"
(cd overlay && find . | cpio -o -H newc -R 0:0 --quiet) | zstd -q -T0 -19 > overlay.cpio.zst
cat initrd.img overlay.cpio.zst > initrd.new
install -m 0644 linux26 "$out/linux26"
mv initrd.new "$out/initrd"
chmod 0644 "$out/initrd"
(cd "$out" && sha256sum linux26 initrd proxmox.iso > SHA256SUMS)
ls -l "$out"
