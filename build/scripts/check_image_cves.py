#!/usr/bin/env python3
"""Daily CVE check for the images this repo builds, opening a GitLab
issue per affected image. Deck card 24.

Two backends, picked by CVE_BACKEND:

  trivy (default)  Runs `trivy image` on each pinned image straight
                   from the registry, by digest or tag. Works with any
                   registry: GitLab's own, zot, Harbor.
  harbor           Reads Harbor's `scan_overview` over the API instead of
                   re-pulling hundreds of MB nightly to recompute what
                   Harbor already computed. Needs a Harbor registry with
                   scanning on. Scope is this repo's submodules (the
                   image_names.txt the CI job writes), not the whole
                   project, which also holds images nothing here builds.

What is judged is the image the deploy repo pins (compose `image:` lines
under this build's registry path), i.e. the one that runs, not the newest
one in the registry: a rebuild pushes a clean image long before anybody
merges its bump. Harbor only: where no pin can be judged, the newest
image stands in and is labelled as such.

Both end in the same findings structure and the same issue logic: one
issue per image, updated in place, closed once the image is clean.

CVE_ISSUE_ON picks the gate: `fixable` (default, a patched version
exists) or `critical`. The card said critical; fixable is the default
because it is the actionable one - dashboard-api sits at 0 Critical
and 0 fixable but 45 High, which a Critical gate calls green.

Registry settings: REGISTRY_URL REGISTRY_PROJECT REGISTRY_USER
REGISTRY_PASSWORD, the old HARBOR_* names, or inside GitLab CI the
instance's own registry (see registry.py).

Required env (both):    BUILD_API_TOKEN CI_API_V4_URL
Optional env: CVE_ISSUE_ON (fixable|critical), CVE_PROJECT_PATH,
  CVE_BACKEND (trivy|harbor), TRIVY_SEVERITY (default HIGH,CRITICAL),
  TRIVY (binary), CVE_IMAGE_NAMES (space separated, restricts the trivy
  backend). Trivy itself reads TRIVY_CACHE_DIR, TRIVY_INSECURE,
  TRIVY_DB_REPOSITORY.

The deploy repo is read by deploy_repo.py, with a read-only token which
it names, deliberately not the one that opens merge requests there.
DEPLOY_READ_PROJECT_PATH names the project (deploy_repo.py has the
default), CVE_DEPLOY_REF (default main) the ref. Without the token the
trivy backend fails, and the harbor backend judges the newest images and
closes nothing. With the token, a failed read ends the job red.
"""
from __future__ import annotations

import os
import re
import sys
from typing import NamedTuple

import requests

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import deploy_repo  # noqa: E402
import registry  # noqa: E402
import trivy_findings  # noqa: E402

LABEL = "cve-scan"
# Starts the part of an issue body which says what the last run could not
# check, below the figures of an earlier run.
UNCHECKED = "<!-- cve-unchecked -->"
# A line with an `image` key, outside a comment.
IMAGE_LINE = re.compile(r"""[^#]*?(?<![\w-])["']?image["']?\s*:(.*)""")
NAME = r"[\w.-]+(?:/[\w.-]+)*"
# The same key at the start of a line or inside a flow mapping.
IMAGE_KEY = re.compile(r"""\s*(?:-\s*)?(?:[^#]*\{[^#]*?)?["']?image["']?\s*:""")
# ${VAR}, ${VAR:-default}, $VAR or {{ var }}.
VARIABLE = r"(?:\$\{[^}]*\}+|\$\w+|\{\{[^}]*\}\})"
SESSION = requests.Session()
SEVERITY_ORDER = ["Critical", "High", "Medium", "Low", "Unknown"]


def env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default if default is not None else "")
    if not value:
        print(f"{name} is empty - see .gitlab-ci.yml's header comment.", file=sys.stderr)
        sys.exit(1)
    return value


def load_image_names(path: str = "image_names.txt") -> list[str]:
    """One image name per line, written by the CI job from
    discover-images.sh - the same discovery build-and-push uses, so an
    image is scanned for exactly as long as it is built."""
    if not os.path.exists(path):
        return []
    seen = []
    for line in open(path):
        name = line.strip()
        if name and name not in seen:
            seen.append(name)
    return seen


# buildx pushes its layer cache as a tag in the same repository, at the
# same moment as the image. It is not an image, Harbor never scans it,
# and it is frequently the NEWEST artifact - so taking the newest
# blindly checked the cache and reported "no completed scan" for the two
# images with the most CVE history.
CACHE_TAGS = {"buildcache"}


def latest_artifact(harbor: str, project: str, auth, name: str) -> dict | None:
    """Newest pushed real image for one repository, with its scan
    results - skipping layer-cache tags."""
    repo = requests.utils.quote(name, safe="")
    url = f"https://{harbor}/api/v2.0/projects/{project}/repositories/{repo}/artifacts"
    resp = SESSION.get(url, auth=auth, timeout=30, params={
        "page_size": 20, "sort": "-push_time", "with_scan_overview": "true"})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    for artifact in resp.json():
        tags = {t["name"] for t in (artifact.get("tags") or [])}
        if tags and not tags <= CACHE_TAGS:
            return artifact
    return None


def pinned_artifact(harbor: str, project: str, auth, name: str, reference: str) -> dict | None:
    """The artifact a tag or digest resolves to, or None if Harbor no
    longer has it."""
    repo = requests.utils.quote(name, safe="")
    url = f"https://{harbor}/api/v2.0/projects/{project}/repositories/{repo}/artifacts/{reference}"
    resp = SESSION.get(url, auth=auth, timeout=30, params={"with_scan_overview": "true"})
    if resp.status_code == 404:
        return None
    resp.raise_for_status()
    return resp.json()


class Target(NamedTuple):
    """One ref to judge. `paths` is empty for the newest-image fallback."""
    ref: str
    paths: list[str]


def is_hit(scan: dict, gate: str) -> bool:
    if gate == "fixable":
        return scan["fixable"] > 0
    return scan["severity"].get("Critical", 0) > 0


def artifact_tag(artifact: dict) -> str:
    tags = [t["name"] for t in (artifact.get("tags") or [])]
    return tags[0] if tags else "<untagged>"


def clean_newer_tag(harbor: str, project: str, auth, name: str,
                    judged: list[dict], gate: str) -> str:
    """The newest image's tag if it is clean and nothing pins it, so the
    issue can say that merging is the fix."""
    newest = latest_artifact(harbor, project, auth, name)
    if newest is None or newest.get("digest") in {a.get("digest") for a in judged}:
        return ""
    scan = scan_summary(newest)
    if scan is None or scan["scan_status"] != "Success" or is_hit(scan, gate):
        return ""
    return artifact_tag(newest)


def scan_summary(artifact: dict) -> dict | None:
    """Harbor nests this under a mime type that has changed between
    versions, so take whichever key is present rather than hardcoding
    one and silently reporting zero findings when it changes."""
    overview = artifact.get("scan_overview") or {}
    for value in overview.values():
        summary = value.get("summary") or {}
        return {
            "scan_status": value.get("scan_status"),
            "total": summary.get("total", 0),
            "fixable": summary.get("fixable", 0),
            "severity": summary.get("summary", {}),
        }
    return None


def issue_body(name: str, results: list[tuple[Target, dict]], gate: str, source: str,
               doubts: list[str], newer: str = "") -> str:
    pinned = bool(results[0][0].paths)
    what = (f"the `{name}` image the deploy repo pins" if pinned
            else f"the newest `{name}` image")
    if source == "trivy":
        severities = os.environ.get("TRIVY_SEVERITY", trivy_findings.DEFAULT_SEVERITY)
        lines = [f"Trivy scan of {what} (severities {severities} only, so the total "
                 "is not an all-severity count):", ""]
    else:
        lines = [f"Harbor's Trivy scan of {what}:", ""]
    if not pinned:
        lines += ["**This is the newest image in the registry, not necessarily the deployed one.** "
                  + ("" if doubts else "No compose file in the deploy repo pins this image."), ""]
    if doubts:
        lines += ["Could not be checked, so this issue is not closed automatically:",
                  *(f"- {d}" for d in doubts), ""]
    for target, scan in results:
        sev = scan["severity"]
        rows = [f"- {k}: {sev[k]}" for k in SEVERITY_ORDER if sev.get(k)]
        where = f" (pinned in {', '.join(f'`{p}`' for p in target.paths)})" if target.paths else ""
        lines += [
            f"- {'scanned' if source == 'trivy' else 'tag'}: `{target.ref}`{where}",
            f"- total findings: {scan['total']}",
            f"- **fixable: {scan['fixable']}**",
            "",
            "Severity breakdown:",
            *(rows or ["- (none)"]),
            "",
        ]
        if scan.get("findings"):
            lines += ["Worst findings:", "", "```",
                      trivy_findings.format_summary(name, scan, limit=10).split("\n", 1)[1],
                      "```", ""]
    if newer:
        lines += [f"**The newer image `{newer}` is clean by `{gate}`.** The fix is to merge "
                  "the bump in the deploy repo. This issue stays open until then.", ""]
    lines += [
        f"`CVE_ISSUE_ON={gate}` decides what opens this. A fixable finding means a "
        "patched version exists upstream, so the fix is a dependency or base-image "
        "bump in the submodule, then a rebuild, then merging the bump in the deploy repo.",
        "",
        "This issue is updated in place by each daily run and closed automatically "
        f"once {'every pinned' if pinned else 'the newest'} image is clean.",
        "",
        f"_Opened automatically by services/build "
        f"({os.environ.get('CI_PIPELINE_URL', 'local run')})._",
    ]
    return "\n".join(lines)


def find_issue(base: str, headers: dict, title: str) -> dict | None:
    resp = SESSION.get(f"{base}/issues", headers=headers, timeout=15,
                       params={"labels": LABEL, "search": title, "in": "title",
                               "state": "all", "per_page": 20})
    resp.raise_for_status()
    for issue in resp.json():
        if issue["title"] == title:
            return issue
    return None


def upsert_issue(base: str, headers: dict, title: str, body: str) -> None:
    existing = find_issue(base, headers, title)
    if existing is None:
        resp = SESSION.post(f"{base}/issues", headers=headers, timeout=15,
                            data={"title": title, "description": body, "labels": LABEL})
        resp.raise_for_status()
        print(f"  opened issue #{resp.json()['iid']}: {title}")
        return
    resp = SESSION.put(f"{base}/issues/{existing['iid']}", headers=headers, timeout=15,
                       data={"description": body, "state_event": "reopen"})
    resp.raise_for_status()
    state = "reopened" if existing["state"] == "closed" else "updated"
    print(f"  {state} issue #{existing['iid']}: {title}")


def note_unchecked(base: str, headers: dict, title: str, unchecked: list[str]) -> None:
    """For a run that found nothing but could not check what is deployed:
    say so on an open issue, without opening or reopening one. The figures
    already there stay, they are the last known ones of what runs and the
    clean ones at hand may be some other image's."""
    existing = find_issue(base, headers, title)
    if existing is None or existing["state"] == "closed":
        return
    old = existing.get("description") or ""
    body = "\n".join([
        old.split(UNCHECKED)[0].rstrip(),
        "",
        UNCHECKED,
        "**The last run could not check what is deployed, so this issue is not "
        "closed automatically:**",
        *(f"- {u}" for u in unchecked),
        "",
        "The figures above are from an earlier run.",
    ])
    if body != old:
        resp = SESSION.put(f"{base}/issues/{existing['iid']}", headers=headers, timeout=15,
                           data={"description": body})
        resp.raise_for_status()
    print(f"  left issue #{existing['iid']} open: {title}")


def close_issue_if_open(base: str, headers: dict, title: str, note: str) -> None:
    """Only ever closes an issue carrying this automation's own label -
    a human's issue about the same image is not this job's to tidy."""
    existing = find_issue(base, headers, title)
    if existing is None or existing["state"] == "closed":
        return
    SESSION.post(f"{base}/issues/{existing['iid']}/notes", headers=headers, timeout=15,
                 data={"body": note}).raise_for_status()
    resp = SESSION.put(f"{base}/issues/{existing['iid']}", headers=headers, timeout=15,
                       data={"state_event": "close"})
    resp.raise_for_status()
    print(f"  closed issue #{existing['iid']}: {title}")


def image_values(content: str, repo: str):
    """(line number, value, ref or None) for every `image` line which is
    not a comment. `ref` is (image name, scannable ref) if the line pins
    an image under `repo` in a form that can be read: `repo/name`, with a
    tag, a digest or both, quoted or not. A digest pin wins over the tag,
    because it is what actually runs."""
    pin = re.compile(
        r"""(["']?)""" + re.escape(repo) + rf"/({NAME})"
        r"(?::(\w[\w.-]*))?(?:@(sha256:[0-9a-f]{64}))?\1")
    for number, line in enumerate(content.splitlines(), 1):
        found = IMAGE_LINE.match(line)
        if not found:
            continue
        value = re.split(r"\s#", found.group(1))[0].strip()
        match = pin.fullmatch(value) if re.match(r"\s*image:\s", line) else None
        ref = None
        if match:
            _, name, tag, digest = match.groups()
            ref = (name, f"{repo}/{name}@{digest}" if digest else f"{repo}/{name}:{tag or 'latest'}")
        yield number, value, ref


def pinned_images(content: str, repo: str) -> list[tuple[str, str]]:
    """(image name, scannable ref) for every readable pin under `repo`
    (the registry path prefix, see registry.py)."""
    return [ref for _, _, ref in image_values(content, repo) if ref]


def names_no_image(line: str, value: str, repo: str) -> bool:
    """True if an `image` line can be any image of this build: the value
    is on another line or behind an alias, or it starts with this build's
    registry path and the name is a variable."""
    value = re.sub(r"^&\S+\s*", "", value)
    if IMAGE_KEY.match(line) and (not value or value[0] in "*>|"):
        return True
    value = value.lstrip("\"'")
    if not value.startswith(f"{repo}/"):
        return False
    name = re.match(rf"(?:{VARIABLE}|[^:@])*", value[len(repo) + 1:]).group()
    return bool(re.search(VARIABLE, name))


def named_images(value: str, repo: str, known) -> set[str]:
    """Which of the known images an unreadable `image` value names. The
    registry host or the namespace may be a variable, so a known name
    counts with the namespace or with a variable directly before it."""
    project = repo.partition("/")[2]
    before = [rf"{VARIABLE}/"]
    if project:
        before.append(rf"(?<![\w.-]){re.escape(project)}/")
    else:
        before.append("/")
    return {n for n in known
            if any(re.search(rf"{b}{re.escape(n)}(?![\w./-])", value) for b in before)}


def found_images(value: str, repo: str) -> set[str]:
    """Image names which an unreadable value spells out itself: behind
    this build's registry path, or behind the namespace where a variable
    stands for the registry. A literal foreign registry does not count."""
    names = set(re.findall(rf"(?<![\w.-]){re.escape(repo)}/({NAME})", value))
    if re.search(VARIABLE, value):
        project = repo.partition("/")[2]
        before = rf"(?<![\w.-]){re.escape(project)}/" if project else rf"{VARIABLE}/"
        names |= set(re.findall(rf"{before}({NAME})(?![\w./{{$-])", value))
    return names


def read_pins(contents: dict[str, str], repo: str,
              wanted: list[str]) -> tuple[dict, dict]:
    """(pins, unread) from the compose files of the deploy repo.

    pins is {name: {ref: [compose files]}}. Any other `image` line which
    names one of the images goes to unread ({name: [why]}): calling such
    an image "not pinned", or judging only its other pins, would let a
    clean one close the issue. A line which can be any image goes to
    unread for all of them. `wanted` empty means every image.

    Known limit: a line whose value is a variable as a whole, or a
    variable form which names no image in one of these ways, is only
    printed. Most such lines are about foreign images, and a doubt for
    every image would keep every issue open.

    A git stack needs no case of its own: its host_vars `version:` pins
    the checkout, and the images it runs are pinned in the compose
    overlay like any other (see open_deploy_mr.py)."""
    pins: dict[str, dict[str, list[str]]] = {}
    for file, content in contents.items():
        for name, ref in pinned_images(content, repo):
            if wanted and name not in wanted:
                continue
            paths = pins.setdefault(name, {}).setdefault(ref, [])
            if file not in paths:
                paths.append(file)

    lines = []  # (file, number, names it is about, None for all of them)
    for file, content in contents.items():
        text = content.splitlines()
        for number, value, ref in image_values(content, repo):
            if ref:
                continue
            if names_no_image(text[number - 1], value, repo):
                print(f"  ! {file} line {number}: the image cannot be told, "
                      "no issue closes.", file=sys.stderr)
                lines.append((file, number, None))
                continue
            names = named_images(value, repo, wanted or pins)
            if not wanted:
                names |= found_images(value, repo)
            if names:
                lines.append((file, number, names))
            elif re.search(VARIABLE, value) or "$" in value:
                print(f"  ! {file} line {number}: `image:` with a variable, "
                      "not checked.", file=sys.stderr)

    known = set(wanted) or set(pins).union(*(n for _, _, n in lines if n))
    unread: dict[str, list[str]] = {}
    for file, number, names in lines:
        for name in sorted(known if names is None else names):
            unread.setdefault(name, []).append(
                f"a pin in the deploy repo could not be read: `{file}` line {number}")
    return pins, unread


def settle(base: str, headers: dict, name: str, results: list[tuple[Target, dict]],
           gate: str, source: str, doubts: list[str], unscanned: list[str],
           newer=None, keep: bool = False) -> bool:
    """The part both backends share: apply the gate, then open, update,
    annotate or close the image's issue. True if the image has findings.

    Only a run which judged everything it knows of may close it. `keep`:
    the deploy repo could not be read, so an issue which exists keeps its
    state and figures."""
    title = f"CVEs in {name}"
    hit = False
    for target, scan in results:
        label = (f"{name}: {target.ref} "
                 + ("(pinned)" if target.paths else "(newest in the registry, not a pin)"))
        summary = (f"{scan['total']} total, {scan['fixable']} fixable, "
                   f"{scan['severity'].get('Critical', 0)} critical")
        if is_hit(scan, gate):
            hit = True
            print(f"  {label}: {summary}")
        else:
            print(f"  {label}: clean by {gate} ({summary})")
    if hit and keep and find_issue(base, headers, title) is not None:
        note_unchecked(base, headers, title, doubts + unscanned)
    elif hit:
        upsert_issue(base, headers, title, issue_body(
            name, results, gate, source, doubts + unscanned, newer() if newer else ""))
    elif doubts:
        note_unchecked(base, headers, title, doubts + unscanned)
    elif results and not unscanned:
        close_issue_if_open(base, headers, title, (
            "The image the deploy repo pins is clean - closing automatically."
            if results[0][0].paths else
            "Newest image is clean - closing automatically. The deploy repo does not pin it."))
    return hit


def scan_with_trivy(base: str, headers: dict, gate: str) -> int:
    """Returns the process exit status: 1 if any scan could not run, so
    an expired registry password shows up as a red job instead of a
    quiet 'clean'."""
    reg = registry.resolve()
    severity = os.environ.get("TRIVY_SEVERITY", trivy_findings.DEFAULT_SEVERITY)
    binary = os.environ.get("TRIVY", "trivy")
    wanted = os.environ.get("CVE_IMAGE_NAMES", "").split() or load_image_names()
    contents, problem = deploy_repo.read_compose_files(SESSION)
    if problem:
        print(f"! {problem} - nothing was scanned, no issue changes.", file=sys.stderr)
        return 1
    pins, unread = read_pins(contents, reg.repo, wanted)
    names = sorted(set(pins) | set(unread))
    if not names:
        print(f"no image under {reg.repo}/ is pinned in the deploy repo - nothing to scan.")
        return 0

    findings = errors = 0
    for name in names:
        doubts = unread.get(name, [])
        for doubt in doubts:
            print(f"  ! {name}: {doubt}.", file=sys.stderr)
        results, unscanned = [], []
        for ref, paths in sorted(pins.get(name, {}).items()):
            try:
                report = trivy_findings.run_trivy(ref, severity, binary, reg.user, reg.password)
            except trivy_findings.TrivyError as e:
                # An unscanned image is unknown, not safe: its issue must
                # not close, and the job fails.
                print(f"  ! {name}: {e}", file=sys.stderr)
                unscanned.append(f"`{ref}` (pinned in {', '.join(paths)}) could not be scanned")
                errors += 1
                continue
            results.append((Target(ref, paths), trivy_findings.summarize(report)))
        if settle(base, headers, name, results, gate, "trivy", doubts, unscanned):
            findings += 1
    print(f"\n{findings} of {len(names)} image(s) have findings"
          + (f", {errors} scan(s) failed." if errors else "."))
    return 1 if errors else 0


def scan_with_harbor(base: str, headers: dict, gate: str, names: list[str]) -> int:
    reg = registry.resolve()
    if reg.source == "gitlab":
        print("CVE_BACKEND=harbor needs a Harbor registry: set REGISTRY_URL and "
              "REGISTRY_PROJECT (or HARBOR_URL and HARBOR_PROJECT). "
              "Use CVE_BACKEND=trivy for the GitLab registry.", file=sys.stderr)
        return 1
    harbor, project = reg.url, reg.project
    auth = (reg.user, reg.password)

    contents, problem = deploy_repo.read_compose_files(SESSION)
    pins, unread = read_pins(contents, reg.repo, names)
    # With a token the read has to work. Without one, judging the newest
    # images is the documented fallback.
    failed = bool(problem) and deploy_repo.configured()
    if problem:
        print(f"! {problem} - judging the newest images, which are NOT confirmed "
              "to be the deployed ones. No issue is closed.", file=sys.stderr)

    findings = 0
    for name in names:
        doubts = unread.get(name, [])
        judged: list[tuple[Target, dict]] = []
        for ref, paths in sorted(pins.get(name, {}).items()):
            # What follows `repo/name:` or `repo/name@`: a tag or a digest.
            reference = ref[len(f"{reg.repo}/{name}") + 1:]
            pin = f"the deploy repo pins `{reference}` ({', '.join(paths)})"
            try:
                artifact = pinned_artifact(harbor, project, auth, name, reference)
            except requests.RequestException as exc:
                # One artifact Harbor chokes on must not cost the other
                # images their run. A broken login still ends the job, on
                # the listing.
                status = getattr(exc.response, "status_code", None)
                doubts.append(f"{pin}, which Harbor could not be asked about "
                              f"({f'HTTP {status}' if status else type(exc).__name__})")
                continue
            if artifact is None:
                doubts.append(f"{pin}, which Harbor no longer has")
                continue
            judged.append((Target(reference, paths), artifact))
        for doubt in doubts:
            print(f"  ! {name}: {doubt}.", file=sys.stderr)
        if problem:
            doubts = [problem, *doubts]
        if not judged:
            newest = latest_artifact(harbor, project, auth, name)
            if newest is None:
                print(f"  {name}: not in Harbor yet - skipping.")
            else:
                judged.append((Target(artifact_tag(newest), []), newest))

        results, unscanned = [], []
        for target, artifact in judged:
            scan = scan_summary(artifact)
            if scan is None or scan["scan_status"] != "Success":
                # Not a clean bill of health: an unscanned image is unknown,
                # not safe, and saying nothing would read as the latter.
                print(f"  ! {name}:{target.ref}: no completed scan in Harbor "
                      f"(status={scan['scan_status'] if scan else 'none'}).", file=sys.stderr)
                where = f" (pinned in {', '.join(target.paths)})" if target.paths else ""
                unscanned.append(f"`{target.ref}`{where} has no completed scan in Harbor")
                continue
            results.append((target, scan))
        newer = None
        if any(target.paths for target, _ in results):
            def newer(name=name, judged=judged):
                return clean_newer_tag(harbor, project, auth, name,
                                       [a for _, a in judged], gate)
        if settle(base, headers, name, results, gate, "harbor", doubts, unscanned, newer,
                  keep=failed):
            findings += 1

    print(f"\n{findings} of {len(names)} image(s) have findings.")
    return 1 if failed else 0


def backend() -> str:
    value = os.environ.get("CVE_BACKEND", "").strip().lower() or "trivy"
    if value not in ("trivy", "harbor"):
        print(f"CVE_BACKEND must be 'trivy' or 'harbor', got {value!r}", file=sys.stderr)
        sys.exit(1)
    return value


def main() -> None:
    chosen = backend()
    names = load_image_names()
    # Harbor needs the list (it has no other idea which images are this
    # repo's). Trivy takes it from what is deployed, the list only narrows.
    if chosen == "harbor" and not names:
        print("no images discovered - nothing to scan.")
        return

    gate = os.environ.get("CVE_ISSUE_ON", "fixable")
    if gate not in ("fixable", "critical"):
        print(f"CVE_ISSUE_ON must be 'fixable' or 'critical', got {gate!r}", file=sys.stderr)
        sys.exit(1)

    api = env("CI_API_V4_URL")
    token = env("BUILD_API_TOKEN")
    path = requests.utils.quote(os.environ.get("CVE_PROJECT_PATH", "services/build"), safe="")
    base, headers = f"{api}/projects/{path}", {"PRIVATE-TOKEN": token}

    print(f"backend: {chosen}")
    try:
        if chosen == "harbor":
            code = scan_with_harbor(base, headers, gate, names)
        else:
            code = scan_with_trivy(base, headers, gate)
    except registry.RegistryConfigError as e:
        print(str(e), file=sys.stderr)
        code = 1
    sys.exit(code)


if __name__ == "__main__":
    main()
