#!/usr/bin/env python3
"""scripts/detect_changes.py decides what auto-deploy rolls out to production
with nobody looking, and what it leaves out is never deployed later. So what
it counts as a changed stack is tested here.

The files and the inventory are faked; no git, no ansible.
"""
import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def load_module():
    spec = importlib.util.spec_from_file_location(
        "detect_changes", os.path.join(REPO, "scripts", "detect_changes.py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


dc = load_module()

HOST_A = "inventory/host_vars/host-a.yml"
BASE = """\
stacks:
  - name: blog
    compose_src: compose/blog
    env_vault: true
  - name: photos
    compose_src: compose/photos
git_stacks:
  - name: dash
    version: aaaa
app_port: 1
secret: !vault |
  $ANSIBLE_VAULT;1.1;AES256
  1111
"""


def stack(*names):
    return [{"name": n} for n in names]


def inventory():
    return {
        "_meta": {"hostvars": {
            "host-a": {"stacks": stack("blog", "photos"), "git_stacks": stack("dash")},
            "host-b": {"stacks": stack("wiki", "blog", "gitlab")},
            "stg": {"stacks": stack("blog", "onlystaging")},
            "bare": {"stacks": []},
        }},
        # As ansible-inventory prints it: the hosts sit in a child group.
        "staging": {"children": ["staging_vms"]},
        "staging_vms": {"hosts": ["stg"]},
    }


class DetectTest(unittest.TestCase):
    def run_detect(self, changed, before=None, after=None, base=True, inv=None,
                   forbidden=("gitlab",)):
        before, after = before or {}, after or {}
        return dc.detect(changed, before.get if base else None, after.get,
                         inv or inventory(), set(forbidden))

    def host_a(self, after, before=BASE):
        return self.run_detect([HOST_A], {HOST_A: before}, {HOST_A: after})

    def test_compose_only(self):
        stacks, hosts, notes = self.run_detect(["compose/photos/docker-compose.yml"])
        self.assertEqual((stacks, hosts, notes), (["photos"], ["host-a"], []))

    def test_shared_logic_does_not_drop_the_stack_change(self):
        stacks, hosts, notes = self.run_detect(
            ["compose/photos/docker-compose.yml", "roles/docker_stack/tasks/main.yml"])
        self.assertEqual((stacks, hosts), (["photos"], ["host-a"]))
        self.assertEqual(len(notes), 1)
        self.assertIn("1 file(s)", notes[0])
        self.assertIn("manual 'deploy' job", notes[0])

    def test_shared_logic_alone_deploys_nothing(self):
        for changed in (["roles/a/tasks/main.yml", "playbooks/deploy.yml"],
                        ["inventory/group_vars/all.yml", "inventory/group_vars/production/v.yml"]):
            stacks, hosts, notes = self.run_detect(changed)
            self.assertEqual((stacks, hosts), ([], []))
            self.assertEqual(len(notes), 1)
            self.assertIn("2 file(s)", notes[0])

    def test_comment_and_formatting_change_nothing(self):
        after = "# a comment\n" + BASE.replace(
            "  - name: photos\n    compose_src: compose/photos\n",
            "  - {compose_src: compose/photos, name: photos}  # same entry\n")
        self.assertEqual(self.host_a(after), ([], [], []))

    def test_git_stack_pin_moved(self):
        stacks, hosts, _ = self.host_a(BASE.replace("version: aaaa", "version: bbbb"))
        self.assertEqual((stacks, hosts), (["dash"], ["host-a"]))

    def test_new_stack_entry(self):
        before = BASE.replace("  - name: photos\n    compose_src: compose/photos\n", "")
        stacks, hosts, _ = self.host_a(BASE, before)
        self.assertEqual((stacks, hosts), (["photos"], ["host-a"]))

    def test_changed_key_of_a_stack_entry(self):
        stacks, hosts, _ = self.host_a(BASE.replace("env_vault: true", "env_vault: false"))
        self.assertEqual((stacks, hosts), (["blog"], ["host-a"]))

    def test_other_variable_counts_for_all_stacks_of_the_host(self):
        stacks, hosts, notes = self.host_a(BASE.replace("app_port: 1", "app_port: 4242"))
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))
        self.assertIn("app_port", " ".join(notes))
        self.assertNotIn("4242", " ".join(notes))

    def test_added_and_removed_variable(self):
        for after in (BASE + "new_var: x\n", BASE.replace("app_port: 1\n", "")):
            self.assertEqual(self.host_a(after)[0], ["blog", "dash", "photos"])

    def test_encrypted_value_is_compared_by_its_text(self):
        stacks, _, notes = self.host_a(BASE.replace("1111", "2222"))
        self.assertEqual(stacks, ["blog", "dash", "photos"])
        self.assertIn("secret", " ".join(notes))
        self.assertNotIn("2222", " ".join(notes))

    def test_removed_stack_entry(self):
        after = BASE.replace("  - name: photos\n    compose_src: compose/photos\n", "")
        stacks, hosts, notes = self.host_a(after)
        self.assertEqual((stacks, hosts), ([], []))
        self.assertIn("photos", notes[0])

    def test_new_file_counts_as_all_new(self):
        stacks, hosts, _ = self.run_detect([HOST_A], {}, {HOST_A: BASE})
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))

    def test_file_in_a_host_directory(self):
        path = "inventory/host_vars/host-a/vars.yml"
        stacks, hosts, _ = self.run_detect([path], {path: "a: 1"}, {path: "a: 2"})
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))

    def test_example_file_is_ignored(self):
        path = "inventory/host_vars/HOSTNAME.yml.example"
        self.assertEqual(self.run_detect([path], {}, {path: "a: 1"}), ([], [], []))

    def test_file_which_does_not_parse(self):
        stacks, hosts, notes = self.host_a("stacks: [unclosed\npassword: hunter2")
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))
        self.assertEqual(len(notes), 1)
        self.assertNotIn("hunter2", notes[0])

    def test_whole_file_vault(self):
        path = "inventory/host_vars/host-a/vault.yml"
        old, new = ("$ANSIBLE_VAULT;1.1;AES256\n" + x for x in ("1111\n", "2222\n"))
        stacks, hosts, notes = self.run_detect([path], {path: old}, {path: new})
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))
        self.assertNotIn("2222", " ".join(notes))
        # Unreadable but unchanged: nothing to deploy.
        self.assertEqual(self.run_detect([path], {path: old}, {path: old}), ([], [], []))

    def test_every_file_ansible_loads_for_a_host(self):
        for name in ("host-a", "host-a.yaml", "host-a.json", "host-a/vault.prod.yml",
                     "host-a/01.vars.yml", "host-a/a.json", "host-a/plain", "host-a/sub/x.yml"):
            path = "inventory/host_vars/" + name
            stacks, hosts, _ = self.run_detect([path], {path: "a: 1"}, {path: "a: 2"})
            self.assertEqual(hosts, ["host-a"], name)

    def test_files_ansible_does_not_load(self):
        for name in ("host-a.bak", "host-a.yml~", ".host-a.yml", "host-a/.hidden.yml",
                     "host-a/a.yml.bak", "host-a/a.yml.orig", "host-a/.a.swp", "host-a/a.yml~",
                     "host-a/.dir/a.yml", "host-a/old.d/a.yml", "HOSTNAME.yml.example"):
            path = "inventory/host_vars/" + name
            self.assertEqual(self.run_detect([path], {path: "a: 1"}, {path: "a: 2"}),
                             ([], [], []), name)

    def test_host_name_with_dots(self):
        inv = {"_meta": {"hostvars": {"h.example": {"stacks": stack("dots")}}}}
        for name in ("h.example", "h.example.yml"):
            path = "inventory/host_vars/" + name
            stacks, _, _ = self.run_detect([path], {path: "a: 1"}, {path: "a: 2"}, inv=inv)
            self.assertEqual(stacks, ["dots"], name)

    def test_every_entry_of_a_name_is_compared(self):
        before = "stacks: [{name: blog, x: 1}, {name: blog, x: 9}]"
        stacks, _, _ = self.host_a(before.replace("x: 1", "x: 2"), before)
        self.assertEqual(stacks, ["blog"])

    def test_odd_yaml_counts_as_unreadable(self):
        for text in ("a: &a [*a]", "a: " + "[" * 3000 + "]" * 3000, "a: !!bool hunter2",
                     "a: !!int ''", "a: !!timestamp hunter2", "a: 2026-13-45", "? [a]\n: 1"):
            stacks, _, notes = self.host_a(text)
            self.assertEqual(stacks, ["blog", "dash", "photos"], text[:30])
            self.assertNotIn("hunter2", " ".join(notes))

    def test_no_value_in_the_notes(self):
        for text in ("{a: 1, password:hunter2}", "stacks: [{name: !vault hunter2}]"):
            _, _, notes = self.host_a(text)
            self.assertNotIn("hunter2", " ".join(notes), text)

    def test_forbidden_stack(self):
        stacks, hosts, notes = self.run_detect(["compose/gitlab/docker-compose.yml"])
        self.assertEqual((stacks, hosts), ([], []))
        self.assertEqual(notes, ["forbidden, not auto-deployed: gitlab"])

    def test_forbidden_stack_from_host_vars(self):
        path = "inventory/host_vars/host-b.yml"
        stacks, _, notes = self.run_detect([path], {path: "a: 1"}, {path: "a: 2"})
        self.assertEqual(stacks, ["blog", "wiki"])
        self.assertIn("forbidden, not auto-deployed: gitlab", notes)

    def test_staging_host(self):
        path = "inventory/host_vars/stg.yml"
        stacks, hosts, _ = self.run_detect(
            [path, "compose/onlystaging/x"], {}, {path: "stacks: [{name: blog}]"})
        self.assertEqual((stacks, hosts), ([], []))

    def test_one_stack_on_two_hosts(self):
        stacks, hosts, _ = self.run_detect(["compose/blog/env.j2"])
        self.assertEqual((stacks, hosts), (["blog"], ["host-a", "host-b"]))

    def test_compose_folder_no_host_has(self):
        stacks, hosts, notes = self.run_detect(["compose/nobody/docker-compose.yml"])
        self.assertEqual((stacks, hosts), ([], []))
        self.assertIn("nobody", notes[0])

    def test_non_ascii_name(self):
        stacks, hosts, _ = self.run_detect(["compose/photos/\u00fc.conf"])
        self.assertEqual((stacks, hosts), (["photos"], ["host-a"]))
        path = "inventory/host_vars/host-a/\u00fc.yml"
        stacks, hosts, _ = self.run_detect([path], {path: "a: 1"}, {path: "a: 2"})
        self.assertEqual((stacks, hosts), (["blog", "dash", "photos"], ["host-a"]))

    def test_no_base(self):
        stacks, hosts, _ = self.run_detect(
            [HOST_A, "compose/wiki/x"], after={HOST_A: BASE}, base=False)
        self.assertEqual((stacks, hosts), (["wiki"], ["host-b"]))


class MainTest(unittest.TestCase):
    def test_exactly_two_lines_when_nothing_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            changed = os.path.join(tmp, "changed.txt")
            inv = os.path.join(tmp, "inventory.json")
            with open(changed, "w") as handle:
                handle.write("README.md\n")
            with open(inv, "w") as handle:
                json.dump(inventory(), handle)
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                dc.main(["--base", "", "--changed", changed, "--inventory", inv])
        self.assertEqual(out.getvalue(), "AUTO_STACKS=\nAUTO_HOSTS=\n")


if __name__ == "__main__":
    unittest.main()
