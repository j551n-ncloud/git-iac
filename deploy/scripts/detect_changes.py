#!/usr/bin/env python3
"""Work out which stacks on which hosts auto-deploy has to run, from the
paths which changed since the last deploy (.gitlab/ci/deploy.yml, detect-changes).

Stdout is a dotenv artifact and holds exactly two lines, AUTO_STACKS and
AUTO_HOSTS. Everything else goes to stderr: GitLab rejects the whole upload
as "Invalid Format" if it contains a comment line, failing the job over a
note nobody needed.

What counts as a changed stack:

  * compose/<name>/...: stack <name>, on every host which has it. Both kinds
    by name: a git stack has a compose overlay in this repo too, so a change
    there is a change to that stack exactly as it is for a docker_stack.
  * inventory/host_vars/: every new or changed entry of `stacks` and
    `git_stacks`. A git stack (roles/git_stack) is pinned by a `version:`
    there, not by a compose file, so the path rule above can never see one:
    merging a pin bump used to deploy nothing at all. Any OTHER variable of
    the host which changed counts for all its stacks, because any of them
    may use it (an env.j2, for example).
  * roles/, playbooks/, inventory/group_vars/: nothing by itself. Such a
    change can alter how EVERY stack deploys, and rolling the whole fleet
    off a role tweak is exactly the blast radius this must avoid. That is
    left to the manual deploy job. It must not drop the OTHER changes of
    the same range: the green auto-deploy run becomes the next diff base,
    so whatever is left out here is never deployed.

host_vars are compared as parsed values, before and after, rather than by
grepping the diff. That keeps it honest in both directions: a comment or
reformatting must not redeploy anything, and a changed value is caught even
if the diff is oddly framed. Unknown YAML tags (!vault) are tolerated and an
encrypted value is compared by its text, never decrypted. A file whose text
changed but which can't be read that way (encrypted as a whole, broken)
counts for all stacks of the host: what it changed is unknown, and leaving
it out would mean never deploying it.

AUTO_STACKS and AUTO_HOSTS are two lists, not pairs: a stack which is on two
hosts is deployed on both when both hosts are in the list for any reason.

Stacks in FORBIDDEN_STACKS (env, comma separated) are dropped here as well
as in the role, so a forbidden stack never even reaches the deploy job's
--limit. Hosts of the group `staging` are deployed by hand, never by a
merge: a stopped or deleted staging LXC would fail the prod run.

Usage: detect_changes.py --base <commit or empty> --changed changed.txt
                         --inventory inventory.json > deploy.env
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Callable

import yaml

# Path -> content, or None if the file does not exist there.
Reader = Callable[[str], "str | None"]

STACK_KEYS = ("stacks", "git_stacks")
SHARED_PREFIXES = ("roles/", "playbooks/", "inventory/group_vars/")
COMPOSE_PATH = re.compile(r"^compose/([^/]+)/")
HOST_VARS_DIR = "inventory/host_vars/"
# What Ansible loads as a vars file (YAML_FILENAME_EXTENSIONS, or none). The
# inventory_ignore_extensions of ansible.cfg are all outside of this.
VARS_EXTENSIONS = ("", ".yml", ".yaml", ".json")
# Only what looks like a variable name is printed: in a mistyped mapping
# (`{password:hunter2}`) the "key" holds the value.
VARIABLE_NAME = re.compile(r"[A-Za-z_]\w*")
MAX_DEPTH = 50


class _TolerantLoader(yaml.SafeLoader):
    pass


def _tagged(loader, suffix, node):
    """Keep the tag and the text of a value only Ansible understands."""
    if isinstance(node, yaml.ScalarNode):
        value = node.value
    elif isinstance(node, yaml.SequenceNode):
        value = loader.construct_sequence(node, deep=True)
    else:
        value = loader.construct_mapping(node, deep=True)
    return (node.tag, value)


_TolerantLoader.add_multi_constructor("", _tagged)


def parse_vars(text: str | None) -> dict | None:
    """A host_vars file as a dict ({} if missing or empty), or None if it
    can't be parsed. The parser's message is dropped on purpose: it quotes
    the file, and job logs must not."""
    if text is None:
        return {}
    try:
        data = yaml.load(text, Loader=_TolerantLoader)
        # Here too, so that a structure which contains itself fails now.
        fingerprint(data)
    # Everything: PyYAML also raises KeyError, IndexError, AttributeError or
    # RecursionError, a crash blocks every deploy, and a traceback can quote
    # a value.
    except Exception:
        return None
    if data is None:
        return {}
    return data if isinstance(data, dict) else None


def fingerprint(value, depth: int = 0) -> str:
    """Comparable form of a parsed value: key order doesn't matter, but the
    type does (`true`, `1` and "1" render differently in a template)."""
    if depth > MAX_DEPTH:
        raise ValueError("nested too deeply")
    depth += 1
    if isinstance(value, dict):
        items = sorted(f"{fingerprint(k, depth)}:{fingerprint(v, depth)}"
                       for k, v in value.items())
        return "{" + ",".join(items) + "}"
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(fingerprint(v, depth) for v in value) + "]"
    return f"{type(value).__name__}={value!r}"


def entries(data: dict, key: str) -> dict[str, str]:
    """stack name -> fingerprint of all its entries, for `stacks` or `git_stacks`."""
    value = data.get(key)
    if not isinstance(value, list):
        return {}
    found: dict[str, str] = {}
    for entry in value:
        # A name which is no plain text (!vault) is never printed.
        if isinstance(entry, dict) and isinstance(entry.get("name"), str) and entry["name"]:
            found[entry["name"]] = found.get(entry["name"], "") + fingerprint(entry)
    return found


def diff_vars(before: dict, after: dict) -> tuple[set[str], set[str], list[str]]:
    """(new or changed stacks, removed stacks, other changed variables)."""
    changed, had, has = set(), set(), set()
    for key in STACK_KEYS:
        old, new = entries(before, key), entries(after, key)
        had |= set(old)
        has |= set(new)
        changed |= {name for name, entry in new.items() if old.get(name) != entry}
    missing = object()
    others = sorted(
        key if isinstance(key, str) and VARIABLE_NAME.fullmatch(key) else "<odd key>"
        for key in set(before) | set(after)
        if key not in STACK_KEYS
        and fingerprint(before.get(key, missing)) != fingerprint(after.get(key, missing)))
    return changed, had - has, others


def group_hosts(inventory: dict, group: str) -> set[str]:
    """Hosts of a group and of its child groups. `ansible-inventory --list`
    does not flatten them, and staging is built from child groups."""
    data = inventory.get(group) or {}
    hosts = set(data.get("hosts") or [])
    for child in data.get("children") or []:
        hosts |= group_hosts(inventory, child)
    return hosts


def deployable_hosts(inventory: dict) -> dict[str, set[str]]:
    """host -> names of its stacks and git stacks, without staging."""
    staging = group_hosts(inventory, "staging")
    hostvars = inventory.get("_meta", {}).get("hostvars", {})
    return {
        host: {name for key in STACK_KEYS for name in entries(v, key)}
        for host, v in hostvars.items() if host not in staging
    }


def compose_changes(changed: list[str]) -> set[str]:
    return {m.group(1) for m in map(COMPOSE_PATH.match, changed) if m}


def host_of(path: str, hosts) -> str | None:
    """The host Ansible loads this file for, or None. <host> with or without
    extension, or anything below <host>/ by the rules of Ansible's loader:
    no hidden files, no backups, no directories with a dot."""
    if not path.startswith(HOST_VARS_DIR):
        return None
    host, *rest = path[len(HOST_VARS_DIR):].split("/")
    if any(part.startswith(".") or part.endswith("~") for part in [host, *rest]):
        return None
    if rest:
        dirs, name = rest[:-1], rest[-1]
        if any(os.path.splitext(d)[1] for d in dirs):
            return None
        return host if os.path.splitext(name)[1] in VARS_EXTENSIONS else None
    if host in hosts:  # a host name with dots, without extension
        return host
    stem, extension = os.path.splitext(host)
    return stem if extension in VARS_EXTENSIONS else None


def host_vars_changes(changed: list[str], read_base: Reader, read_now: Reader,
                      hosts: dict[str, set[str]]) -> tuple[set[tuple[str, str]], list[str]]:
    """((host, stack) pairs to deploy, notes) from the changed host_vars."""
    pairs, notes = set(), []
    for path in changed:
        host = host_of(path, hosts)
        if host is None:
            continue
        if host not in hosts:
            notes.append(f"{path}: {host} is staging or not in the inventory, not auto-deployed")
            continue
        text_before, text_now = read_base(path), read_now(path)
        after = parse_vars(text_now)
        if after is None:
            if text_now != text_before:
                notes.append(f"{path}: changed and not a readable YAML mapping, "
                             f"deploying all stacks of {host}")
                pairs |= {(host, name) for name in hosts[host]}
            continue
        before = parse_vars(text_before)
        if before is None:
            notes.append(f"{path}: not readable at the base, counting all of it as new")
            before = {}
        stacks, removed, others = diff_vars(before, after)
        if removed:
            notes.append(f"{host}: stack entry removed, nothing is deployed or stopped "
                         f"for it: {', '.join(sorted(removed))}")
        if others:
            notes.append(f"{host}: changed variables ({', '.join(others)}), "
                         "deploying all its stacks")
            stacks |= hosts[host]
        unknown = stacks - hosts[host]
        if unknown:
            notes.append(f"{host}: not among its stacks in the inventory: "
                         f"{', '.join(sorted(unknown))}")
        pairs |= {(host, name) for name in stacks & hosts[host]}
    return pairs, notes


def detect(changed: list[str], read_base: Reader | None, read_now: Reader,
           inventory: dict, forbidden: set[str]) -> tuple[list[str], list[str], list[str]]:
    """(stacks, hosts, notes). Without read_base (no base commit) host_vars
    are not compared: detecting nothing is the safe answer there, the manual
    deploy job still works."""
    hosts = deployable_hosts(inventory)
    notes = []

    shared = [p for p in changed if p.startswith(SHARED_PREFIXES)]
    if shared:
        notes.append(f"shared deploy logic changed ({len(shared)} file(s)): only the stacks "
                     "which changed themselves are deployed. Run the manual 'deploy' job "
                     "to roll it out everywhere.")

    compose = compose_changes(changed)
    pairs = {(host, name) for host, names in hosts.items() for name in names & compose}
    orphans = compose - {name for _, name in pairs} - forbidden
    if orphans:
        notes.append("changed but not in any host's stacks (staging not counted): "
                     f"{', '.join(sorted(orphans))}")

    if read_base is not None:
        from_vars, more = host_vars_changes(changed, read_base, read_now, hosts)
        pairs |= from_vars
        notes += more

    skipped = ({name for _, name in pairs} | compose) & forbidden
    if skipped:
        notes.append(f"forbidden, not auto-deployed: {', '.join(sorted(skipped))}")
    pairs = {(host, name) for host, name in pairs if name not in forbidden}

    return (sorted({name for _, name in pairs}),
            sorted({host for host, _ in pairs}),
            notes)


def read_file(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    # A host_vars file which became a directory, or the other way round.
    except (FileNotFoundError, IsADirectoryError, NotADirectoryError):
        return None


def git_reader(ref: str) -> Reader:
    def read(path: str) -> str | None:
        # cat-file, not show: show prints a listing for a directory.
        proc = subprocess.run(["git", "cat-file", "blob", f"{ref}:{path}"], capture_output=True,
                              encoding="utf-8", errors="replace")
        return proc.stdout if proc.returncode == 0 else None
    return read


def commit_exists(ref: str) -> bool:
    return subprocess.run(["git", "cat-file", "-e", f"{ref}^{{commit}}"],
                          capture_output=True).returncode == 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True, help="commit to compare with, or empty")
    parser.add_argument("--changed", required=True, help="changed paths, one per line")
    parser.add_argument("--inventory", required=True, help="ansible-inventory --list output")
    args = parser.parse_args(argv)

    with open(args.changed, encoding="utf-8") as handle:
        changed = [line.strip() for line in handle if line.strip()]
    with open(args.inventory, encoding="utf-8") as handle:
        inventory = json.load(handle)
    forbidden = {s for s in os.environ.get("FORBIDDEN_STACKS", "").split(",") if s}

    base = args.base.strip()
    read_base = None
    # A base which git can't resolve would make every file look new.
    if base and commit_exists(base):
        read_base = git_reader(base)
    else:
        print("no usable base commit, host_vars are not compared", file=sys.stderr)

    stacks, hosts, notes = detect(changed, read_base, read_file, inventory, forbidden)
    for note in notes:
        print(note, file=sys.stderr)
    print(f"AUTO_STACKS={','.join(stacks)}")
    print(f"AUTO_HOSTS={','.join(hosts)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
