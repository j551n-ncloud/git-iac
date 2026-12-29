#!/usr/bin/env bash
# bin/adopt end to end: this machine is the host to adopt. Real sshd with a
# root password, real Docker, the real bootstrap and deploy playbooks. Only
# the Proxmox API is a stand-in.
#
# It changes this machine (root password, sshd settings, a deploy user with
# sudo, containers, `docker image prune -af`), so it runs only where that
# does not matter: ADOPT_E2E=throwaway, as root, set in the CI workflow.
set -euo pipefail
[ "${ADOPT_E2E:-}" = throwaway ] || { echo "only for a throwaway machine, see the header" >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "needs root" >&2; exit 2; }

src=$(cd "$(dirname "$0")/../.." && pwd)
work=$(mktemp -d)
cp -r "$src/infra" "$src/deploy" "$work/"
cd "$work/infra"
ok() { echo "ok: $*"; }
die() { echo "FAIL: $*" >&2; exit 1; }

echo "== a host with a root password and no key"
export HOME=/root
mkdir -p /root/.ssh /etc/ssh/sshd_config.d
rm -f /root/.ssh/authorized_keys
echo 'root:one-time-pw' | chpasswd
printf 'PermitRootLogin yes\nPasswordAuthentication yes\n' > /etc/ssh/sshd_config.d/00-adopt-test.conf
ssh-keygen -A >/dev/null
systemctl stop ssh.socket ssh.service 2>/dev/null || true
pkill -x sshd || true
mkdir -p /run/sshd    # systemd removes it with the service
/usr/sbin/sshd -p 22
sleep 1
ssh-keyscan 127.0.0.1 2>/dev/null > /root/.ssh/known_hosts
ssh-keygen -q -t ed25519 -N '' -f "$work/key"
eval "$(ssh-agent)" >/dev/null
trap 'ssh-agent -k >/dev/null; kill "${api:-}" 2>/dev/null || true; rm -rf "$work"' EXIT
ssh-add -q "$work/key"
sed -i "s|^deploy_public_key:.*|deploy_public_key: \"$(cat "$work/key.pub")\"|" inventory/group_vars/all.yml

echo "== a stand-in for the Proxmox API"
mkdir -p "$work/api"
cat > "$work/api.py" <<'PY'
import http.server, json
CONFIG = {"net0": "name=eth0,bridge=vmbr0,ip=127.0.0.1/24", "cores": 2, "memory": 3072, "swap": 512,
          "rootfs": "local-lvm:vm-150-disk-0,size=16G", "unprivileged": 1}
REPLIES = {"/api2/json/cluster/resources?type=vm":
               [{"vmid": 150, "name": "oldbox", "node": "pve1", "type": "lxc", "status": "running"}],
           "/api2/json/nodes/pve1/lxc/150/config": CONFIG}
class Api(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        ok = self.path in REPLIES and self.headers["Authorization"] == "PVEAPIToken=t@pve!x=s"
        self.send_response(200 if ok else 403)
        self.end_headers()
        self.wfile.write(json.dumps({"data": REPLIES.get(self.path)}).encode() if ok else b"")
    def log_message(self, *args): pass
http.server.HTTPServer(("127.0.0.1", 8006), Api).serve_forever()
PY
python3 "$work/api.py" & api=$!
echo '{"proxmox_api_url": "http://127.0.0.1:8006", "proxmox_api_token_id": "t@pve!x", "proxmox_api_token_secret": "s"}' > .proxmox.json
sleep 1

echo "== two stacks that already run"
mkdir -p /srv/notes /srv/wiki
cat > /srv/notes/docker-compose.yml <<'YML'
services:
  web:
    image: busybox:1.37
    command: ["sleep", "infinity"]
    init: true
    environment:
      PLAIN: ${PLAIN}
      QUOTED: ${QUOTED}
      SINGLE: ${SINGLE}
      EMPTY: ${EMPTY}
      BRACES: ${BRACES}
    volumes: ["data:/data"]
volumes:
  data:
YML
cat > /srv/notes/.env <<'ENV'
# OLD_PASSWORD=grandma
PLAIN=hunter2-plain
QUOTED="hunter2 # not a comment"
SINGLE='hunter2 $HOME "x"'
EMPTY=
BRACES='hunter2 {{ 1 + 1 }}'
ENV
chmod 600 /srv/notes/.env
sed 's/web:/page:/; /environment:/,/BRACES/d' /srv/notes/docker-compose.yml > /srv/wiki/compose.yaml
docker compose --project-directory /srv/notes -f /srv/notes/docker-compose.yml up -d --quiet-pull
docker compose --project-directory /srv/wiki -f /srv/wiki/compose.yaml up -d
docker exec notes-web-1 sh -c 'echo precious > /data/file'
docker exec wiki-page-1 sh -c 'echo precious > /data/file'
app_env() { docker exec "$1" env | grep -E '^(PLAIN|QUOTED|SINGLE|EMPTY|BRACES)=' | sort; }
app_env notes-web-1 > "$work/env-before"
started=$(docker inspect -f '{{.Id}} {{.State.StartedAt}}' notes-web-1 wiki-page-1)

echo "== adopt host"
printf '#!/bin/sh\necho one-time-pw\n' > "$work/askpass"; chmod +x "$work/askpass"
export SSH_ASKPASS="$work/askpass" SSH_ASKPASS_REQUIRE=force
cp -r inventory "$work/inventory-before"
bin/adopt host 127.0.0.1 --check
diff -r inventory "$work/inventory-before" || die "--check changed the inventory"
bin/adopt host 127.0.0.1 --yes
unset SSH_ASKPASS SSH_ASKPASS_REQUIRE
grep -qx 'oldbox  ansible_host=127.0.0.1  proxmox_node=pve1  proxmox_vmid=150 lxc_memory=3072' inventory/02-services \
  || die "inventory line: $(grep oldbox inventory/02-services)"
ssh -o BatchMode=yes deploy@127.0.0.1 sudo -n true || die "deploy cannot log in"
[ "$(wc -l < /root/.ssh/authorized_keys)" = 1 ] || die "root's authorized_keys"
ok "one inventory line, one key, deploy user with sudo"
bin/adopt host 127.0.0.1 --yes | grep -q 'can log in already' || die "second run"
[ "$(grep -c oldbox inventory/02-services)" = 1 ] || die "a second line"
ok "a second run changes nothing"

echo "== adopt stack"
(umask 077; openssl rand -base64 24 > ../deploy/.vault_pass.txt)
bin/adopt stack oldbox | tee "$work/list"
[ "$(grep -cE '/srv/(notes|wiki) ' "$work/list")" = 2 ] || die "list of stacks"
bin/adopt stack oldbox /srv/notes --yes | tee "$work/out"
bin/adopt stack oldbox /srv/wiki --yes | tee -a "$work/out"
[ "$(grep -c 'recreates 1 container' "$work/out")" = 2 ] || die "the dry run must announce both restarts"
! grep -rE 'hunter2|grandma' "$work/out" ../deploy/compose/notes ../deploy/inventory || die "a secret in plain text"
[ "$started" = "$(docker inspect -f '{{.Id}} {{.State.StartedAt}}' notes-web-1 wiki-page-1)" ] || die "adopt touched a container"
ok "both stacks in the repo, secrets encrypted, containers untouched"

echo "== the first real deploy"
deploy() {
  (cd ../deploy && ansible-playbook -i ../infra/inventory -i inventory playbooks/deploy.yml \
    --limit oldbox --vault-password-file .vault_pass.txt)
}
deploy
app_env notes-web-1 | diff "$work/env-before" - || die "the containers got other values"
for c in notes-web-1 wiki-page-1; do
  [ "$(docker exec "$c" cat /data/file)" = precious ] || die "$c lost its volume"
done
ok "same values, same volumes"
ids=$(docker ps -q --no-trunc)
deploy
[ "$ids" = "$(docker ps -q --no-trunc)" ] || die "the second deploy recreated containers"
ok "the second deploy changes nothing"
