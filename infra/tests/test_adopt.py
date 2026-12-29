"""bin/adopt without a real host: the parsers, the search in Proxmox, and one
full `adopt stack` in a copy of infra/ and deploy/ with stand-ins for ssh,
sudo and docker. The end-to-end test is adopt_e2e.sh."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

INFRA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEPLOY = os.path.join(os.path.dirname(INFRA), "deploy")


def load(path):
    loader = importlib.machinery.SourceFileLoader("adopt", path)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader("adopt", loader))
    loader.exec_module(module)
    return module


adopt = load(os.path.join(INFRA, "bin", "adopt"))


class HostLine(unittest.TestCase):
    TEXT = "[a]\none ansible_host=1.1.1.1\n\n# note\n# old ansible_host=1.1.1.9\n[b]\n# empty\n[ab]\nx y=1"

    def test_after_the_last_host_of_the_group(self):
        self.assertIn("one ansible_host=1.1.1.1\nNEW\n\n# note\n", adopt.add_host_line(self.TEXT, "a", "NEW"))

    def test_empty_group(self):
        self.assertIn("[b]\nNEW\n# empty\n", adopt.add_host_line(self.TEXT, "b", "NEW"))

    def test_last_line_without_newline(self):
        self.assertTrue(adopt.add_host_line(self.TEXT, "ab", "NEW").endswith("x y=1\nNEW\n"))

    def test_nothing_else_changes(self):
        self.assertEqual(adopt.add_host_line(self.TEXT, "a", "NEW").replace("NEW\n", ""), self.TEXT)

    def test_unknown_group(self):
        self.assertIsNone(adopt.add_host_line(self.TEXT, "c", "NEW"))


class Env(unittest.TestCase):
    def test_values_stay_as_written(self):
        text = ("# a comment with PASSWORD=old\n\nA=1\nexport B = two # note\nC=\"x # y\" # z\nD='it $HOME'\n"
                "E=\nF=a=b==\nG=\"line one\nline two\"\nH=${A}-x\n")
        self.assertEqual(adopt.parse_env(text), [
            ("A", "1"), ("B", "two # note"), ("C", '"x # y" # z'), ("D", "'it $HOME'"), ("E", ""), ("F", "a=b=="),
            ("G", '"line one\nline two"'), ("H", "${A}-x")])

    def test_errors_name_the_line_and_not_the_value(self):
        for text in ("A=1\nhunter2\n", 'A=1\nB="hunter2\n'):
            with self.assertRaises(adopt.Stop) as e:
                adopt.parse_env(text)
            self.assertIn("line 2", str(e.exception))
            self.assertNotIn("hunter2", str(e.exception))

    def test_vault_names(self):
        self.assertEqual(adopt.vault_names("my-app", [("DB.PASS", "x"), ("DB_PASS", "y"), ("EMPTY", ""), ("A", "1")]),
                         {"DB.PASS": "vault_my_app_db_pass", "DB_PASS": "vault_my_app_db_pass_2",
                          "A": "vault_my_app_a"})


class Stacks(unittest.TestCase):
    ENTRY = ["- name: new", "  path: /srv/new"]

    def test_forms(self):
        for before, after in {
            "---\n# x\n": "---\n# x\n\nstacks:\n  - name: new\n    path: /srv/new\n",
            "stacks: []  # none\nx: 1\n": "stacks:  # none\n  - name: new\n    path: /srv/new\nx: 1\n",
            "stacks:\n  # first\n  - name: a\n": "stacks:\n  - name: new\n    path: /srv/new\n  # first\n  - name: a\n",
            "stacks:\n- name: a\nx: 1\n": "stacks:\n- name: new\n  path: /srv/new\n- name: a\nx: 1\n",
        }.items():
            self.assertEqual(adopt.add_stack(before, self.ENTRY), after)

    def test_other_forms_are_left_alone(self):
        for text in ("stacks: [{name: a}]\n", 'stacks: "{{ x }}"\n', "stacks:\nx: 1\n", "stacks:\n  - a\nstacks:\n"):
            self.assertIsNone(adopt.add_stack(text, self.ENTRY))


class PlainSecrets(unittest.TestCase):
    def test_finds_literals_only(self):
        compose = ("services:\n  a:\n    environment:\n      DB_PASSWORD: hunter2\n      API_TOKEN: ${API_TOKEN}\n"
                   "      KEY_FILE: /run/key\n      URL: postgres://u:pw@db/x\n      URL2: postgres://u:${PW}@db/x\n")
        config = {"services": {"a": {"environment": {
            "DB_PASSWORD": "hunter2", "API_TOKEN": "from-env", "KEY_FILE": "/run/key", "URL": "postgres://u:pw@db/x"}}}}
        self.assertEqual(adopt.plain_secrets(compose, config), [(4, "DB_PASSWORD"), (7, "a URL with a password")])


class FakeProxmox(adopt.Proxmox):
    def __init__(self, replies):
        self.replies = replies

    def get(self, path):
        if path not in self.replies:
            raise adopt.urllib.error.URLError("403")
        return self.replies[path]


class Search(unittest.TestCase):
    LXC = {"vmid": 101, "name": "box", "node": "n1", "type": "lxc", "status": "running"}
    VM = {"vmid": 102, "name": "vm", "node": "n1", "type": "qemu", "status": "running"}
    REPLIES = {
        "cluster/resources?type=vm": [LXC, VM, {"vmid": 9, "template": 1, "type": "qemu", "node": "n1"}],
        "nodes/n1/lxc/101/config": {"net0": "name=eth0,ip=10.0.0.5/24", "cores": 4, "memory": 1024, "swap": 0,
                                    "rootfs": "local:101,size=1T", "unprivileged": 1},
        "nodes/n1/qemu/102/config": {"memory": "2048"},
        "nodes/n1/qemu/102/agent/network-get-interfaces": {"result": [{"ip-addresses": [{"ip-address": "10.0.0.6"}]}]},
    }

    def test_static_agent_vmid(self):
        api = FakeProxmox(self.REPLIES)
        self.assertEqual((api.find("10.0.0.5")[0]["vmid"], api.find("10.0.0.5")[2]), (101, True))
        self.assertEqual((api.find("10.0.0.6")[0]["vmid"], api.find("10.0.0.6")[2]), (102, False))
        self.assertEqual(api.find("10.0.0.7", 102)[0]["vmid"], 102)

    def test_no_match(self):
        with self.assertRaisesRegex(adopt.Stop, "10.0.0.50"):    # not the .5 of vmid 101
            FakeProxmox(self.REPLIES).find("10.0.0.50")

    def test_two_guests_with_one_address(self):
        other = dict(self.LXC, vmid=103)
        replies = dict(self.REPLIES, **{"cluster/resources?type=vm": [self.LXC, other],
                                        "nodes/n1/lxc/103/config": self.REPLIES["nodes/n1/lxc/101/config"]})
        with self.assertRaisesRegex(adopt.Stop, "more than one"):
            FakeProxmox(replies).find("10.0.0.5")

    def test_sizes(self):
        self.assertEqual(adopt.sizes(self.LXC, self.REPLIES["nodes/n1/lxc/101/config"]), {
            "lxc_cores": 4, "lxc_memory": 1024, "lxc_swap": 0, "lxc_disk_gb": 1024, "lxc_unprivileged": True})
        self.assertEqual(adopt.sizes(self.VM, self.REPLIES["nodes/n1/qemu/102/config"]),
                         {"vm_cores": 1, "vm_memory": 2048})


SSH = """#!/bin/sh
# ssh [options] user@host command: runs the command here
while [ $# -gt 1 ]; do shift; done
exec sh -c "$1"
"""
DOCKER = """#!/bin/sh
case "$*" in
  "ps "*) cat "$FAKE/ps" ;;
  *"config --format json") cat "$FAKE/config" ;;
  *) echo "unexpected: docker $*" >&2; exit 1 ;;
esac
"""


@unittest.skipUnless(os.path.isdir(os.path.join(DEPLOY, "inventory")) and shutil.which("ansible-playbook"),
                     "needs ansible and the deploy folder next to infra")
class FullStack(unittest.TestCase):
    COMPOSE = "services:\n  web:\n    image: nginx:1\n    environment:\n      PW: ${PW}\n"
    ENV = "# old: PW=grandma\nPW=\"hunter2 # x\"\nEMPTY=\nTZ=Europe/Berlin\n"

    def setUp(self):
        self.tmp = os.path.realpath(self.enterContext(tempfile.TemporaryDirectory()))
        skip = shutil.ignore_patterns(".git", ".venv*", ".proxmox.json", ".vault_pass.txt", "vault*.yml", "__pycache__")
        for part in (INFRA, DEPLOY):
            shutil.copytree(part, os.path.join(self.tmp, os.path.basename(part)), ignore=skip)
        self.deploy = os.path.join(self.tmp, "deploy")
        self.write("deploy/.vault_pass.txt", "test\n")
        self.folder = os.path.join(self.tmp, "srv", "notes")
        self.write("srv/notes/compose.yaml", self.COMPOSE)
        self.write("srv/notes/.env", self.ENV)
        self.containers([f"notes|{self.folder}/compose.yaml|web|False"])
        self.write("fake/config", json.dumps({"name": "notes", "services": {"web": {"environment": {"PW": "x"}}}}))
        for name, text in {"ssh": SSH, "docker": DOCKER, "stat": "#!/bin/sh\necho deploy\n",
                           "sudo": "#!/bin/sh\nshift\nexec \"$@\"\n"}.items():
            self.write("bin/" + name, text)
            os.chmod(os.path.join(self.tmp, "bin", name), 0o755)
        self.enterContext(mock.patch.dict(os.environ, {
            "PATH": os.path.join(self.tmp, "bin") + os.pathsep + os.environ["PATH"],
            "FAKE": os.path.join(self.tmp, "fake")}))
        self.adopt = load(os.path.join(self.tmp, "infra", "bin", "adopt"))
        self.before = self.files()

    def write(self, name, text):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def containers(self, rows):
        self.write("fake/ps", "\n".join(rows) + "\n")

    def files(self):
        found = {}
        for base, _, names in os.walk(self.tmp):
            for name in names:
                if "__pycache__" not in base and ".ansible" not in base:
                    with open(os.path.join(base, name), "rb") as f:
                        found[os.path.relpath(os.path.join(base, name), self.tmp)] = f.read()
        return found

    def call(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = self.adopt.main(["stack", "app1", *args])
        return code, out.getvalue()

    def test_writes_an_encrypted_stack(self):
        code, out = self.call(self.folder, "--yes")
        self.assertEqual(code, 0, out)
        after = self.files()
        new = {name: text.decode() for name, text in after.items() if self.before.get(name) != text}
        self.assertEqual(set(new), {
            "deploy/compose/notes/docker-compose.yml", "deploy/compose/notes/env.j2",
            "deploy/inventory/group_vars/production/vault_notes.yml", "deploy/inventory/host_vars/app1.yml"})
        self.assertEqual(new["deploy/compose/notes/docker-compose.yml"], self.COMPOSE)
        self.assertEqual(new["deploy/compose/notes/env.j2"],
                         "PW={{ vault_notes_pw }}\nEMPTY=\nTZ={{ vault_notes_tz }}\n")
        for secret in ("hunter2", "grandma", "Europe/Berlin"):
            self.assertNotIn(secret, out + "".join(new.values()))
        self.assertIn("recreates 1 container", out)

        code, out = self.call(self.folder, "--yes")    # a second run
        self.assertEqual(code, 1)
        self.assertIn("in the repo already", out)
        self.assertEqual(self.files(), after)

    def test_check_and_no_write_nothing(self):
        self.assertEqual(self.call(self.folder, "--check")[0], 0)
        with mock.patch("builtins.input", return_value=""):
            self.assertEqual(self.call(self.folder)[0], 1)
        self.assertEqual(self.files(), self.before)

    def test_a_failed_check_removes_the_files(self):
        failed = subprocess.CompletedProcess([], 1, "no", "")
        with mock.patch.object(self.adopt, "playbook", return_value=failed):
            code, out = self.call(self.folder, "--yes")
        self.assertEqual(code, 1, out)
        self.assertIn("removed its files", out)
        self.assertEqual(self.files(), self.before)

    def test_refuses_what_a_deploy_would_break(self):
        file = f"{self.folder}/compose.yaml"
        for rows, reason in {
            (): "No container",
            (f"other|{file}|web|False",): "empty volumes",
            (f"notes|{file}|web|False", f"notes|{file}|old|False"): "would remove them: old",
            (f"notes|{file},{self.folder}/o.yaml|web|False",): "more than one compose file",
        }.items():
            self.containers(rows)
            code, out = self.call(self.folder, "--yes")
            self.assertEqual(code, 1)
            self.assertIn(reason, out)
        self.containers([f"notes|{file}|web|False"])
        self.assertEqual(self.files(), self.before)


if __name__ == "__main__":
    unittest.main()
